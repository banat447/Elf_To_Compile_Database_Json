"""ELF and DWARF inspection utilities.

Uses pyelftools to inspect ELF headers, sections, top-level DW_TAG_compile_unit
DIEs, .debug_line headers, .GCC.command.line, .comment, and raw .debug_macro /
.debug_macinfo sections. Reading only top-level CU DIEs avoids most
vendor-specific DWARF type/expression extensions from embedded compilers
(GHS, ARMCC, IAR, etc.).
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from elftools.elf.elffile import ELFFile


# Standard DWARF DW_LANG_* constants mapped to C/C++ standard names.
DW_LANG_TO_STD: dict[int, tuple[str, str | None]] = {
    0x0001: ("c", "c89"),        # DW_LANG_C89
    0x0002: ("c", None),         # DW_LANG_C (unspecific)
    0x0004: ("c++", None),       # DW_LANG_C_plus_plus
    0x000C: ("c", "c99"),        # DW_LANG_C99
    0x001D: ("c", "c11"),        # DW_LANG_C11
    0x001A: ("c++", "c++11"),    # DW_LANG_C_plus_plus_11
    0x0021: ("c++", "c++14"),    # DW_LANG_C_plus_plus_14
    0x002A: ("c++", "c++17"),    # DW_LANG_C_plus_plus_17
    0x002B: ("c++", "c++20"),    # DW_LANG_C_plus_plus_20
    0x002C: ("c", "c17"),        # DW_LANG_C17
    0x003E: ("c", "c23"),        # DW_LANG_C23
}

# ELF e_machine values to default Clang target triples (architecture prefix).
EM_TO_ARCH_INFO: dict[str, tuple[str, str]] = {
    "EM_ARM": ("arm", "arm-none-eabi"),
    "EM_AARCH64": ("aarch64", "aarch64-none-elf"),
    "EM_X86_64": ("x86_64", "x86_64-pc-linux-gnu"),
    "EM_386": ("i386", "i386-pc-linux-gnu"),
    "EM_RISCV": ("riscv32", "riscv32-unknown-elf"),
    "EM_PPC": ("powerpc", "powerpc-none-eabi"),
    "EM_PPC64": ("powerpc64", "powerpc64-none-elf"),
    "EM_TRICORE": ("tricore", "arm-none-eabi"),
    "EM_V850": ("v850", "arm-none-eabi"),
    "EM_MIPS": ("mips", "mips-none-elf"),
    "EM_AVR": ("avr", "avr-unknown-elf"),
    "EM_MSP430": ("msp430", "msp430-none-elf"),
}

RUNTIME_PATH_PATTERNS = (
    "/usr/src/",
    "/usr/lib/",
    "/build/arm-none-eabi-",
    "newlib/",
    "libgcc/",
    "libgloss/",
    "crt0.",
    "crti.",
    "crtn.",
    "crt1.",
    "crtbegin",
    "crtend",
    "Scrt1.",
    "abi-note.",
    "init.c",
    "elf-init.c",
)

NOTABLE_SECTIONS = (
    ".debug_info",
    ".debug_line",
    ".debug_str",
    ".debug_abbrev",
    ".debug_macro",
    ".debug_macinfo",
    ".GCC.command.line",
    ".comment",
    ".ghsinfo",
    ".secinfo",
    ".ARM.attributes",
    ".iar.debug_line",
    ".iar.rtmodel",
    ".iar_vfe_header",
    ".note.gnu.build-id",
)


@dataclass
class CompileUnitInfo:
    """Information extracted from a single DWARF DW_TAG_compile_unit."""

    cu_offset: int
    dwarf_version: int
    name: str
    comp_dir: str
    producer: str
    language_code: int | None = None
    language: str = "c"
    inferred_std: str | None = None
    compiler_family: str = "unknown"
    producer_has_flags: bool = False
    comment_command_line: str = ""
    comment_has_flags: bool = False
    include_dirs: list[str] = field(default_factory=list)
    included_files: list[str] = field(default_factory=list)
    is_runtime: bool = False
    parse_error: str | None = None

    @property
    def has_flags(self) -> bool:
        return self.producer_has_flags or self.comment_has_flags

    @property
    def full_source_path(self) -> str:
        if not self.name:
            return ""
        if _is_abs_any_os(self.name) or not self.comp_dir:
            return self.name
        return _join_any_os(self.comp_dir, self.name)


@dataclass
class ElfInspectionReport:
    """Summary of an ELF file's debug info and embedded compilation flags."""

    elf_path: str
    machine: str
    bits: int
    endian: str
    inferred_target: str
    has_dwarf: bool
    notable_sections: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    iar_comment_commands: dict[str, str] = field(default_factory=dict)
    gcc_command_line: list[str] = field(default_factory=list)
    macro_defines: list[str] = field(default_factory=list)
    compiler_families: list[str] = field(default_factory=list)
    compile_units: list[CompileUnitInfo] = field(default_factory=list)
    flag_sources: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def user_compile_units(self) -> list[CompileUnitInfo]:
        """Return deduplicated user CUs (merging per-section CUs emitted by compilers like IAR)."""
        by_path: dict[str, CompileUnitInfo] = {}
        ordered: list[CompileUnitInfo] = []
        for cu in self.compile_units:
            if cu.is_runtime or not cu.name:
                continue
            key = _norm_path_key(cu.full_source_path)
            if key not in by_path:
                merged = CompileUnitInfo(
                    cu_offset=cu.cu_offset,
                    dwarf_version=cu.dwarf_version,
                    name=cu.name,
                    comp_dir=cu.comp_dir,
                    producer=cu.producer,
                    language_code=cu.language_code,
                    language=cu.language,
                    inferred_std=cu.inferred_std,
                    compiler_family=cu.compiler_family,
                    producer_has_flags=cu.producer_has_flags,
                    comment_command_line=cu.comment_command_line,
                    comment_has_flags=cu.comment_has_flags,
                    include_dirs=list(cu.include_dirs),
                    included_files=list(cu.included_files),
                    is_runtime=cu.is_runtime,
                    parse_error=cu.parse_error,
                )
                by_path[key] = merged
                ordered.append(merged)
            else:
                existing = by_path[key]
                for d in cu.include_dirs:
                    if d not in existing.include_dirs:
                        existing.include_dirs.append(d)
                for f in cu.included_files:
                    if f not in existing.included_files:
                        existing.included_files.append(f)
                if not existing.comment_command_line and cu.comment_command_line:
                    existing.comment_command_line = cu.comment_command_line
                    existing.comment_has_flags = cu.comment_has_flags
                if not existing.producer_has_flags and cu.producer_has_flags:
                    existing.producer = cu.producer
                    existing.producer_has_flags = True
                if not existing.inferred_std and cu.inferred_std:
                    existing.inferred_std = cu.inferred_std
        return ordered

    @property
    def has_embedded_flags(self) -> bool:
        if not self.has_dwarf or not self.user_compile_units:
            return False
        return bool(
            self.gcc_command_line
            or any(cu.has_flags for cu in self.user_compile_units)
        )

    @property
    def flag_status(self) -> str:
        if not self.has_dwarf or not self.user_compile_units:
            return "none"
        if self.has_embedded_flags:
            return "full"
        if self.macro_defines or any(cu.include_dirs for cu in self.user_compile_units):
            return "partial"
        return "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "elf_path": self.elf_path,
            "machine": self.machine,
            "bits": self.bits,
            "endian": self.endian,
            "inferred_target": self.inferred_target,
            "has_dwarf": self.has_dwarf,
            "flag_status": self.flag_status,
            "has_embedded_flags": self.has_embedded_flags,
            "flag_sources": self.flag_sources,
            "compiler_families": self.compiler_families,
            "notable_sections": self.notable_sections,
            "comments": self.comments,
            "gcc_command_line": self.gcc_command_line,
            "macro_defines_count": len(self.macro_defines),
            "compile_units_total": len(self.compile_units),
            "user_compile_units_count": len(self.user_compile_units),
            "user_compile_units": [
                {
                    "name": cu.name,
                    "comp_dir": cu.comp_dir,
                    "full_source_path": cu.full_source_path,
                    "dwarf_version": cu.dwarf_version,
                    "producer": cu.producer,
                    "compiler_family": cu.compiler_family,
                    "producer_has_flags": cu.producer_has_flags,
                    "comment_has_flags": cu.comment_has_flags,
                    "language": cu.language,
                    "inferred_std": cu.inferred_std,
                    "include_dirs": cu.include_dirs,
                    "included_files_count": len(cu.included_files),
                    "parse_error": cu.parse_error,
                }
                for cu in self.user_compile_units
            ],
            "warnings": self.warnings,
        }


def _is_abs_any_os(path: str) -> bool:
    if path.startswith("/") or path.startswith("\\"):
        return True
    return len(path) >= 2 and path[1] == ":" and path[0].isalpha()


def _join_any_os(base: str, rel: str) -> str:
    if "\\" in base and "/" not in base:
        return base.rstrip("\\") + "\\" + rel.lstrip("\\")
    return posixpath.normpath(posixpath.join(base, rel))


IAR_SOURCE_EXTENSIONS = (".c", ".cc", ".cpp", ".cxx", ".cp", ".c++", ".s", ".asm")

IAR_FLAGS_WITH_ARG = {
    "-o",
    "-I",
    "-D",
    "-U",
    "-f",
    "--cpu",
    "--fpu",
    "--endian",
    "--dlib_config",
    "--preinclude",
    "--dependencies",
    "--preprocess",
    "--predef_macros",
    "--output",
    "--diag_suppress",
    "--diag_remark",
    "--diag_warning",
    "--diag_error",
    "--diag_default",
    "--lock_regs",
    "--guard_calls",
    "--section",
    "-l",
    "-lA",
    "-lB",
    "-lC",
    "-lD",
    "-la",
    "-lb",
    "-lc",
    "-ld",
}

IAR_OPTIONAL_ARG_PREFIXES = ("--dependencies=", "--preprocess=")


def _split_command_tokens(text: str) -> list[str]:
    """Split a flag string into tokens while tolerating Windows backslash paths.

    Handles Windows-style quoted paths ending with a trailing backslash before
    the closing quote, e.g. `-I "C:\\Program Files\\inc\\"` (common in IAR .comment).
    """
    tokens: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch.isspace():
                if buf:
                    tokens.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def _norm_path_key(path: str) -> str:
    """Case-folded, slash-normalized path key for matching Windows/POSIX paths."""
    norm = path.replace("\\", "/").strip()
    if not norm:
        return ""
    norm = posixpath.normpath(norm).rstrip("/")
    return norm.lower()


def _extract_iar_source_paths(cmd: str) -> list[str]:
    """Extract all source file paths from an IAR .comment command line.

    Supports both single-file invocations and multi-file compilation (--mfc),
    where multiple source files may appear before, between, or after compiler flags.
    """
    tokens = _split_command_tokens(cmd)
    sources: list[str] = []
    fallback: str | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in IAR_FLAGS_WITH_ARG:
            i += 2
            continue
        if tok.startswith(IAR_OPTIONAL_ARG_PREFIXES):
            if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        lower = tok.lower()
        base = posixpath.basename(lower.replace("\\", "/"))
        if lower.endswith(IAR_SOURCE_EXTENSIONS):
            if tok not in sources:
                sources.append(tok)
        elif fallback is None and not base.endswith(".exe") and not base.startswith("icc"):
            fallback = tok
        i += 1
    if not sources and fallback:
        sources.append(fallback)
    return sources


def _infer_std_from_iar_comment(cmd: str) -> str | None:
    tokens = _split_command_tokens(cmd)
    for tok in tokens:
        if tok == "--c89":
            return "c89"
        if tok == "--c99":
            return "c99"
        if tok == "--c11":
            return "c11"
        if tok == "--c18":
            return "c17"
    return None


def _parse_iar_comment_entries(comments: list[str]) -> tuple[dict[str, str], list[tuple[list[str], str]]]:
    """Parse per-object IAR C/C++ compiler invocations from the ELF .comment section.

    IAR's ilink linker stores per-object compiler invocations under an
    'Input comments:' marker as triplets:
        <obj_path>:
        IAR ANSI C/C++ Compiler V...
        "<source_file.c>" -D ... -I ... --cpu=... ...

    With multi-file compilation (--mfc), a single triplet may list multiple source
    files in the command line. Every extracted source file is mapped to that raw
    command line string.
    """
    commands: dict[str, str] = {}
    invocations: list[tuple[list[str], str]] = []
    iar_banners = (
        "IAR ANSI C/C++ Compiler",
        "IAR C/C++ Compiler",
        "IAR C Compiler",
        "IAR C++ Compiler",
    )
    i = 0
    while i < len(comments):
        entry = comments[i].strip()
        if entry.startswith(iar_banners):
            if i + 1 < len(comments):
                cmd = comments[i + 1].strip()
                if cmd:
                    srcs = _extract_iar_source_paths(cmd)
                    if srcs:
                        for src in srcs:
                            commands[_norm_path_key(src)] = cmd
                        invocations.append((srcs, cmd))
                i += 2
                continue
        i += 1
    return commands, invocations


def _parse_iar_comment_commands(comments: list[str]) -> dict[str, str]:
    """Return a normalized-source-path -> raw command line map from IAR .comment."""
    return _parse_iar_comment_entries(comments)[0]


def _decode_bytes(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


def detect_compiler_family(text: str, sections: list[str] | None = None) -> str:
    """Identify compiler family from DW_AT_producer or .comment text."""
    lower = text.lower()
    if "green hills" in lower or "ghs" in lower or "ccarm" in lower or "ccppc" in lower:
        return "ghs"
    if "armclang" in lower or ("arm compiler 6" in lower):
        return "armclang"
    if "armcc" in lower or "arm c/c++ compiler" in lower or "arm compiler 5" in lower:
        return "armcc"
    if "clang" in lower:
        return "clang"
    if "gnu c" in lower or "gcc:" in lower or "gnu as" in lower:
        return "gcc"
    if "iar " in lower or "iar ansi" in lower:
        return "iar"
    if "texas instruments" in lower or "ti arm" in lower:
        return "ti"
    if sections and (".iar.rtmodel" in sections or ".iar.debug_line" in sections):
        return "iar"
    if sections and (".ghsinfo" in sections or ".secinfo" in sections):
        return "ghs"
    return "unknown"


def producer_contains_flags(producer: str, compiler_family: str) -> bool:
    """Heuristically determine whether DW_AT_producer includes compiler flags."""
    if not producer:
        return False
    # Look for typical CLI flag tokens separated by whitespace (e.g. -I, -D, -std=, -mcpu=, -O, --)
    # Avoid matching dates like 2026-01-03 or hyphens inside version strings like "x86_64-pc-linux-gnu".
    flag_pattern = re.compile(
        r"(?:^|\s)(?:-(?:I|D|U|O|g|W|f|m|std=|march=|mtune=|mcpu=|mfpu=|mfloat-abi=|isystem|include|c99|cpu=|bsp)\S*|--(?:c99|gnu|cpu|apcs|thumb|arm)\S*)"
    )
    if flag_pattern.search(producer):
        return True
    # Clang with -grecord-command-line sometimes embeds compiler flags like "-g" or "-Wall"
    if compiler_family in ("clang", "armclang") and " -g" in producer:
        return True
    return False


def _infer_std_from_producer(producer: str) -> str | None:
    m = re.search(r"(?:^|\s)-std=([a-zA-Z0-9+]+)", producer)
    if m:
        return m.group(1)
    # GCC producer starts with e.g. "GNU C99 15.2.1 ..." or "GNU C11 ..." or "GNU C17 ..."
    m = re.match(r"GNU\s+C(89|90|99|11|17|18|23)\b", producer)
    if m:
        return f"c{m.group(1)}"
    if re.search(r"(?:^|\s)--?c99\b", producer):
        return "c99"
    if re.search(r"(?:^|\s)--?c11\b", producer):
        return "c11"
    return None


def _is_runtime_cu(name: str, comp_dir: str, producer: str) -> bool:
    combined = f"{comp_dir}/{name}".replace("\\", "/")
    if not name or name.endswith((".s", ".S", ".asm")):
        return True
    if producer.startswith("GNU AS") or "IAR Assembler" in producer or "Assembler" in producer:
        return True
    for pat in RUNTIME_PATH_PATTERNS:
        if pat in combined:
            return True
    return False


def _parse_null_strings(data: bytes) -> list[str]:
    return [s.decode("utf-8", errors="replace") for s in data.split(b"\x00") if s]


def _read_uleb128(data: bytes, offset: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            break
        shift += 7
    return result, offset


def _extract_debug_macro_defines(elffile: ELFFile) -> list[str]:
    """Extract top-level macro definitions from .debug_macro (DWARF5) or .debug_macinfo (DWARF2-4).

    Only extracts macros defined at line 0 (command-line / built-in -D defines) so
    we don't flood results with every #define from every header.
    """
    defines: list[str] = []
    seen: set[str] = set()

    def _add(macro_str: str) -> None:
        macro_str = macro_str.strip()
        if not macro_str:
            return
        # Skip compiler built-in macros starting with __ (e.g. __STDC__, __GNUC__, __ATOMIC_*)
        name = macro_str.split(" ", 1)[0].split("(", 1)[0]
        if name.startswith("__") or name in ("_LP64", "_STDC_PREDEF_H", "unix", "linux"):
            return
        # Convert "FOO 1" -> "FOO=1", "FOO" -> "FOO"
        if " " in macro_str:
            k, v = macro_str.split(" ", 1)
            entry = f"{k}={v}" if v != "" else k
        else:
            entry = macro_str
        if entry not in seen:
            seen.add(entry)
            defines.append(entry)

    # 1. DWARF4/5 .debug_macro
    sec_macro = elffile.get_section_by_name(".debug_macro")
    sec_str = elffile.get_section_by_name(".debug_str")
    if sec_macro is not None:
        data = sec_macro.data()
        str_data = sec_str.data() if sec_str is not None else b""
        endian = "<" if elffile.little_endian else ">"
        pos = 0
        while pos + 3 <= len(data):
            version = int.from_bytes(data[pos:pos + 2], "little" if endian == "<" else "big")
            flags = data[pos + 2]
            pos += 3
            if version not in (4, 5):
                break
            offset_size = 8 if (flags & 0x01) else 4
            if flags & 0x02:  # debug_line_offset_flag
                pos += offset_size
            if flags & 0x04:  # opcode_operands_table_flag
                if pos >= len(data):
                    break
                entry_count = data[pos]
                pos += 1
                for _ in range(entry_count):
                    if pos >= len(data):
                        break
                    pos += 1  # opcode
                    n_ops, pos = _read_uleb128(data, pos)
                    pos += n_ops

            # Parse macro entries until opcode 0
            while pos < len(data):
                op = data[pos]
                pos += 1
                if op == 0:
                    break
                if op in (1, 2):  # DW_MACRO_define / undef (inline string)
                    lineno, pos = _read_uleb128(data, pos)
                    end = data.find(b"\x00", pos)
                    if end == -1:
                        pos = len(data)
                        break
                    s = data[pos:end].decode("utf-8", errors="replace")
                    pos = end + 1
                    if op == 1 and lineno == 0:
                        _add(s)
                elif op in (5, 6):  # DW_MACRO_define_strp / undef_strp
                    lineno, pos = _read_uleb128(data, pos)
                    if pos + offset_size > len(data):
                        pos = len(data)
                        break
                    str_off = int.from_bytes(
                        data[pos:pos + offset_size], "little" if endian == "<" else "big"
                    )
                    pos += offset_size
                    if op == 5 and lineno == 0 and str_off < len(str_data):
                        end = str_data.find(b"\x00", str_off)
                        s = str_data[str_off:end if end != -1 else len(str_data)].decode("utf-8", errors="replace")
                        _add(s)
                elif op == 3:  # DW_MACRO_start_file
                    _, pos = _read_uleb128(data, pos)
                    _, pos = _read_uleb128(data, pos)
                elif op == 4:  # DW_MACRO_end_file
                    pass
                elif op == 7:  # DW_MACRO_import
                    pos += offset_size
                elif op in (8, 9):  # define_sup / undef_sup
                    _, pos = _read_uleb128(data, pos)
                    pos += offset_size
                elif op == 10:  # import_sup
                    pos += offset_size
                elif op in (11, 12):  # define_strx / undef_strx
                    _, pos = _read_uleb128(data, pos)
                    _, pos = _read_uleb128(data, pos)
                else:
                    # Unknown vendor macro opcode; bail out of this unit safely.
                    pos = len(data)
                    break

    # 2. Legacy DWARF2-4 .debug_macinfo
    sec_macinfo = elffile.get_section_by_name(".debug_macinfo")
    if sec_macinfo is not None:
        data = sec_macinfo.data()
        pos = 0
        while pos < len(data):
            op = data[pos]
            pos += 1
            if op == 0:
                continue
            if op in (1, 2):  # DW_MACINFO_define / undef
                lineno, pos = _read_uleb128(data, pos)
                end = data.find(b"\x00", pos)
                if end == -1:
                    break
                s = data[pos:end].decode("utf-8", errors="replace")
                pos = end + 1
                if op == 1 and lineno == 0:
                    _add(s)
            elif op == 3:  # DW_MACINFO_start_file
                _, pos = _read_uleb128(data, pos)
                _, pos = _read_uleb128(data, pos)
            elif op == 4:  # DW_MACINFO_end_file
                pass
            elif op == 255:  # DW_MACINFO_vendor_ext
                _, pos = _read_uleb128(data, pos)
                end = data.find(b"\x00", pos)
                pos = len(data) if end == -1 else end + 1
            else:
                break

    return defines


def _extract_line_program_paths(dwarfinfo: Any, cu: Any, comp_dir: str) -> tuple[list[str], list[str]]:
    """Extract include directories and included file paths from a CU's .debug_line header."""
    include_dirs: list[str] = []
    included_files: list[str] = []
    try:
        lp = dwarfinfo.line_program_for_CU(cu)
        if lp is None:
            return include_dirs, included_files
        header = lp.header
        raw_dirs = header.get("include_directory", []) or []
        raw_files = header.get("file_entry", []) or []

        decoded_dirs = [_decode_bytes(d) for d in raw_dirs]
        for d in decoded_dirs:
            if d and d not in include_dirs:
                include_dirs.append(d)

        dwarf_ver = header.get("version", cu["version"])
        for fe in raw_files:
            fname = _decode_bytes(fe.name)
            if not fname:
                continue
            dir_idx = fe.dir_index
            resolved_dir = ""
            if dwarf_ver >= 5:
                # DWARF5: dir_index is 0-based into include_directory
                if 0 <= dir_idx < len(decoded_dirs):
                    resolved_dir = decoded_dirs[dir_idx]
            else:
                # DWARF2-4: dir_index == 0 means comp_dir; 1..N indexes include_directory[dir_idx - 1]
                if dir_idx == 0:
                    resolved_dir = comp_dir
                elif 1 <= dir_idx <= len(decoded_dirs):
                    resolved_dir = decoded_dirs[dir_idx - 1]

            if _is_abs_any_os(fname):
                full_path = fname
            elif resolved_dir:
                full_path = _join_any_os(resolved_dir, fname)
            elif comp_dir:
                full_path = _join_any_os(comp_dir, fname)
            else:
                full_path = fname

            if full_path not in included_files:
                included_files.append(full_path)
    except Exception:
        pass
    return include_dirs, included_files


def inspect_elf(elf_path: str | os.PathLike[str]) -> ElfInspectionReport:
    """Inspect an ELF file for DWARF info, compilation units, and embedded flags."""
    path_str = str(Path(elf_path))
    with open(path_str, "rb") as f:
        elffile = ELFFile(f)
        machine = str(elffile.header["e_machine"])
        bits = elffile.elfclass
        endian = "little" if elffile.little_endian else "big"

        _, inferred_target = EM_TO_ARCH_INFO.get(machine, ("unknown", "arm-none-eabi"))
        if machine == "EM_RISCV" and bits == 64:
            inferred_target = "riscv64-unknown-elf"

        section_names = [s.name for s in elffile.iter_sections() if s.name]
        notable = [name for name in NOTABLE_SECTIONS if name in section_names]

        comments: list[str] = []
        sec_comment = elffile.get_section_by_name(".comment")
        if sec_comment is not None:
            comments = _parse_null_strings(sec_comment.data())

        iar_comment_cmds, iar_invocations = _parse_iar_comment_entries(comments)
        iar_keys_by_base: dict[str, list[str]] = {}
        for k in iar_comment_cmds:
            base = posixpath.basename(k)
            iar_keys_by_base.setdefault(base, []).append(k)
        matched_iar_keys: set[str] = set()
        cmd_template_cu: dict[str, CompileUnitInfo] = {}

        gcc_cmd_line: list[str] = []
        sec_gcc_cl = elffile.get_section_by_name(".GCC.command.line")
        if sec_gcc_cl is not None:
            gcc_cmd_line = _parse_null_strings(sec_gcc_cl.data())

        macro_defines = _extract_debug_macro_defines(elffile)

        # Check specifically for .debug_info (pyelftools' has_dwarf_info() also
        # returns True when only .eh_frame unwind info is present in stripped ELFs).
        has_dwarf = elffile.get_section_by_name(".debug_info") is not None
        report = ElfInspectionReport(
            elf_path=path_str,
            machine=machine,
            bits=bits,
            endian=endian,
            inferred_target=inferred_target,
            has_dwarf=has_dwarf,
            notable_sections=notable,
            comments=comments,
            iar_comment_commands=iar_comment_cmds,
            gcc_command_line=gcc_cmd_line,
            macro_defines=macro_defines,
        )

        families: set[str] = set()
        for c in comments:
            fam = detect_compiler_family(c, notable)
            if fam != "unknown":
                families.add(fam)

        if has_dwarf:
            dwarfinfo = elffile.get_dwarf_info()
            for cu in dwarfinfo.iter_CUs():
                try:
                    top_die = cu.get_top_DIE()
                    attrs = top_die.attributes
                    name = _decode_bytes(attrs["DW_AT_name"].value) if "DW_AT_name" in attrs else ""
                    comp_dir = _decode_bytes(attrs["DW_AT_comp_dir"].value) if "DW_AT_comp_dir" in attrs else ""
                    producer = _decode_bytes(attrs["DW_AT_producer"].value) if "DW_AT_producer" in attrs else ""
                    lang_code = int(attrs["DW_AT_language"].value) if "DW_AT_language" in attrs else None

                    lang, std = DW_LANG_TO_STD.get(lang_code, ("c", None)) if lang_code is not None else ("c", None)
                    prod_std = _infer_std_from_producer(producer)
                    if prod_std:
                        std = prod_std

                    fam = detect_compiler_family(producer, notable)
                    if fam != "unknown":
                        families.add(fam)

                    has_flags = producer_contains_flags(producer, fam)
                    inc_dirs, inc_files = _extract_line_program_paths(dwarfinfo, cu, comp_dir)
                    is_rt = _is_runtime_cu(name, comp_dir, producer)

                    cu_info = CompileUnitInfo(
                        cu_offset=cu.cu_offset,
                        dwarf_version=cu["version"],
                        name=name,
                        comp_dir=comp_dir,
                        producer=producer,
                        language_code=lang_code,
                        language=lang,
                        inferred_std=std,
                        compiler_family=fam,
                        producer_has_flags=has_flags,
                        include_dirs=inc_dirs,
                        included_files=inc_files,
                        is_runtime=is_rt,
                    )

                    # Match per-file IAR .comment command line if present
                    if iar_comment_cmds and cu_info.full_source_path:
                        key = _norm_path_key(cu_info.full_source_path)
                        matched_key: str | None = key if key in iar_comment_cmds else None
                        if matched_key is None:
                            base = posixpath.basename(key)
                            candidates = iar_keys_by_base.get(base, [])
                            if len(candidates) == 1:
                                matched_key = candidates[0]
                        if matched_key is not None:
                            matched_cmd = iar_comment_cmds[matched_key]
                            cu_info.comment_command_line = matched_cmd
                            cu_info.comment_has_flags = True
                            if not cu_info.inferred_std:
                                cu_info.inferred_std = _infer_std_from_iar_comment(matched_cmd)
                            matched_iar_keys.add(matched_key)
                            cmd_template_cu.setdefault(matched_cmd, cu_info)

                    report.compile_units.append(cu_info)
                except Exception as exc:
                    report.warnings.append(f"CU at 0x{cu.cu_offset:x}: {exc}")
                    report.compile_units.append(
                        CompileUnitInfo(
                            cu_offset=cu.cu_offset,
                            dwarf_version=cu["version"],
                            name="",
                            comp_dir="",
                            producer="",
                            parse_error=str(exc),
                        )
                    )

            # IAR multi-file compilation (--mfc) commonly emits a single DW_TAG_compile_unit
            # for a whole batch of source files. Synthesize CUs for any remaining source files
            # listed in an MFC .comment invocation so none are dropped.
            for srcs, cmd in iar_invocations:
                tokens = _split_command_tokens(cmd)
                is_mfc = len(srcs) > 1 or "--mfc" in tokens
                if not is_mfc:
                    continue
                template = cmd_template_cu.get(cmd)
                cmd_std = _infer_std_from_iar_comment(cmd)
                for src in srcs:
                    src_key = _norm_path_key(src)
                    if src_key in matched_iar_keys:
                        continue
                    if _is_runtime_cu(src, "", ""):
                        continue
                    lower_src = src.lower()
                    lang = "c++" if lower_src.endswith((".cc", ".cpp", ".cxx", ".cp", ".c++")) else "c"
                    inferred_std = cmd_std or (
                        template.inferred_std
                        if template is not None and template.language == lang
                        else None
                    )
                    report.compile_units.append(
                        CompileUnitInfo(
                            cu_offset=template.cu_offset if template is not None else 0,
                            dwarf_version=template.dwarf_version if template is not None else 0,
                            name=src,
                            comp_dir="",
                            producer=template.producer if template is not None else "",
                            language=lang,
                            inferred_std=inferred_std,
                            compiler_family="iar",
                            comment_command_line=cmd,
                            comment_has_flags=True,
                            is_runtime=False,
                        )
                    )
                    matched_iar_keys.add(src_key)
        else:
            report.warnings.append("No DWARF debug sections found in ELF file (file may be stripped).")

        user_families = {
            cu.compiler_family
            for cu in report.user_compile_units
            if cu.compiler_family != "unknown"
        }
        if user_families:
            report.compiler_families = sorted(user_families)
        else:
            report.compiler_families = sorted(families) if families else ["unknown"]

        # Record where flags / build hints were found.
        if any(cu.producer_has_flags for cu in report.user_compile_units):
            report.flag_sources.append("DW_AT_producer")
        if any(cu.comment_has_flags for cu in report.user_compile_units):
            report.flag_sources.append(".comment (IAR)")
        if report.gcc_command_line and report.user_compile_units:
            report.flag_sources.append(".GCC.command.line")
        if report.macro_defines:
            if ".debug_macro" in notable:
                report.flag_sources.append(".debug_macro")
            if ".debug_macinfo" in notable:
                report.flag_sources.append(".debug_macinfo")
        if any(cu.include_dirs for cu in report.user_compile_units):
            report.flag_sources.append(".debug_line (include dirs)")

        return report
