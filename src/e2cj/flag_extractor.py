"""Compiler flag extraction, translation, and flags-file loading."""

from __future__ import annotations

import os
import posixpath
import re
import shlex
from pathlib import Path

from .elf_inspector import (
    IAR_OPTIONAL_ARG_PREFIXES,
    IAR_SOURCE_EXTENSIONS,
    CompileUnitInfo,
    ElfInspectionReport,
    _split_command_tokens,
)

# Flags that should be stripped because they are linker/codegen/driver-only or
# break clangd when fed as compilation arguments.
DROP_EXACT_FLAGS = {
    "-c",
    "-S",
    "-E",
    "-g",
    "-g0",
    "-g1",
    "-g2",
    "-g3",
    "-ggdb",
    "-ggdb3",
    "-grecord-gcc-switches",
    "-gno-record-gcc-switches",
    "-frecord-gcc-switches",
    "-grecord-command-line",
    "-gno-record-command-line",
    "-fverbose-asm",
    "-save-temps",
    "-pipe",
    "-v",
    "-MMD",
    "-MD",
    "-MP",
    "-MM",
    "-M",
    "-G",  # GHS debug flag
}

DROP_PREFIX_FLAGS = (
    "-Wl,",
    "-Wa,",
    "-Wp,-MD",
    "-specs=",
    "--specs=",
    "-gdwarf",
    "-fdebug-",
    "-ffile-prefix-map=",
    "-fmacro-prefix-map=",
    "-fstack-usage",
    "-fdump-",
    "-fdiagnostics-",
    "-mrecord-mcount",
    "-mtune=",
    "-march=",  # Let clangd use --target + -mcpu instead of GCC-specific march strings
    "-plugin",
    "-B",
)

# Flags that consume a following argument token which must also be dropped.
DROP_WITH_ARG_FLAGS = {
    "-o",
    "-MF",
    "-MT",
    "-MQ",
    "-T",
    "-L",
    "-l",
    "-auxbase",
    "-auxbase-strip",
    "-dumpbase",
    "-dumpbase-ext",
    "-dumpdir",
}

# Flags that consume a following argument token that we WANT to keep together.
KEEP_WITH_ARG_FLAGS = {
    "-I",
    "-isystem",
    "-iquote",
    "-idirafter",
    "-include",
    "-imacros",
    "-D",
    "-U",
    "-x",
    "--target",
    "--sysroot",
}


def load_flags_file(flags_file: str | os.PathLike[str]) -> list[str]:
    """Load compiler flags from a plain text file (one flag per line).

    Ignores blank lines and lines starting with '#' or '//'.
    Supports either single flags per line (`-DBOARD_REV=2`, `-Iinclude`) or
    flag+argument pairs on one line (`-I path/with spaces`).
    """
    flags: list[str] = []
    with open(flags_file, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            # Preserve Windows backslashes when splitting: posix=False only if needed,
            # otherwise standard shlex with escaped backslashes.
            tokens = _split_command_tokens(line)
            flags.extend(tokens)
    return flags


def extract_flags_from_comment_command(
    cmd_line: str,
    compiler_family: str,
    *,
    raw: bool = False,
) -> list[str]:
    """Extract (and optionally translate) compiler flags from a per-file .comment command line."""
    tokens = _split_command_tokens(cmd_line)
    if not tokens:
        return []
    if raw:
        return tokens
    if compiler_family == "iar":
        return translate_iar_flags(tokens)
    # Drop leading source file path if it doesn't start with '-'
    if not tokens[0].startswith("-"):
        tokens = tokens[1:]
    if compiler_family in ("ghs", "armcc"):
        return translate_embedded_flags(tokens, compiler_family)
    return tokens


def _normalize_arm_cpu_name(cpu: str) -> str:
    """Normalize IAR/ARMCC CPU names like 'Cortex-M0+' -> 'cortex-m0plus'."""
    name = cpu.strip().lower().replace("+", "plus")
    return name


def translate_iar_flags(flags: list[str]) -> list[str]:
    """Translate IAR iccarm command-line flags to Clang/clangd-compatible flags."""
    iar_drop_exact = {
        "-e",
        "-r",
        "--debug",
        "--mfc",
        "--discard_unused_publics",
        "--no_discard_unused_publics",
        "--no_bom",
        "--utf8_text_in",
        "--only_stdout",
        "--no_system_include",
        "--no_clustering",
        "--no_cse",
        "--no_unroll",
        "--no_inline",
        "--no_code_motion",
        "--no_tbaa",
        "--no_scheduling",
        "--no_size_constraints",
        "--use_c++_inline",
        "--vla",
        "--remarks",
        "--warnings_are_errors",
        "--silent",
        "--no_warnings",
        "--no_wrap_diagnostics",
        "--require_prototypes",
        "--strict",
        "--enable_multibytes",
        "-Oh",
        "-Ohs",
        "-Ohz",
        "-Ol",
        "-Om",
        "-On",
    }
    iar_drop_with_arg = {
        "-o",
        "-f",
        "--output",
        "--preprocess",
        "--predef_macros",
        "--dlib_config",
        "--dependencies",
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
    iar_drop_prefixes = (
        "--diag_",
        "--dlib_config=",
        "--dependencies=",
        "--lock_regs=",
        "--section=",
        "--char_is_",
        "--enum_is_",
        "--aeabi",
        "--align_sp_on_irq",
        "--no_path_in_file_macros",
        "--output=",
        "-O",
    )

    out: list[str] = []
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok in iar_drop_with_arg:
            i += 2
            continue
        if tok.startswith(IAR_OPTIONAL_ARG_PREFIXES):
            # IAR forms like `--dependencies=ns path/to/file.d` take a separate filename arg.
            if i + 1 < len(flags) and not flags[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if tok in iar_drop_exact:
            i += 1
            continue
        if tok.startswith("--cpu="):
            out.append(f"-mcpu={_normalize_arm_cpu_name(tok.split('=', 1)[1])}")
        elif tok == "--cpu" and i + 1 < len(flags):
            out.append(f"-mcpu={_normalize_arm_cpu_name(flags[i + 1])}")
            i += 1
        elif tok == "--endian=little":
            out.append("-mlittle-endian")
        elif tok == "--endian=big":
            out.append("-mbig-endian")
        elif tok == "--endian" and i + 1 < len(flags):
            endian = flags[i + 1].strip().lower()
            if endian == "little":
                out.append("-mlittle-endian")
            elif endian == "big":
                out.append("-mbig-endian")
            i += 1
        elif tok.startswith("--fpu="):
            fpu = tok.split("=", 1)[1].strip().lower()
            if fpu == "none":
                out.append("-mfloat-abi=soft")
            elif "vfpv4_sp" in fpu or "fpv4_sp" in fpu:
                out.extend(["-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"])
            elif "fpv5_sp" in fpu:
                out.extend(["-mfpu=fpv5-sp-d16", "-mfloat-abi=hard"])
            elif "fpv5_d16" in fpu:
                out.extend(["-mfpu=fpv5-d16", "-mfloat-abi=hard"])
        elif tok == "--fpu" and i + 1 < len(flags):
            fpu = flags[i + 1].strip().lower()
            if fpu == "none":
                out.append("-mfloat-abi=soft")
            elif "vfpv4_sp" in fpu or "fpv4_sp" in fpu:
                out.extend(["-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"])
            elif "fpv5_sp" in fpu:
                out.extend(["-mfpu=fpv5-sp-d16", "-mfloat-abi=hard"])
            elif "fpv5_d16" in fpu:
                out.extend(["-mfpu=fpv5-d16", "-mfloat-abi=hard"])
            i += 1
        elif tok == "--c89":
            out.append("-std=c89")
        elif tok == "--c99":
            out.append("-std=c99")
        elif tok == "--c11":
            out.append("-std=c11")
        elif tok == "--c18":
            out.append("-std=c17")
        elif tok.startswith("--preinclude="):
            out.extend(["-include", tok.split("=", 1)[1]])
        elif tok == "--preinclude" and i + 1 < len(flags):
            out.extend(["-include", flags[i + 1]])
            i += 1
        elif tok == "-I" and i + 1 < len(flags):
            out.extend(["-I", flags[i + 1].rstrip("\\/") or flags[i + 1]])
            i += 1
        elif tok.startswith("-I") and len(tok) > 2:
            out.append("-I" + (tok[2:].rstrip("\\/") or tok[2:]))
        elif tok in ("-D", "-U") and i + 1 < len(flags):
            out.extend([tok, flags[i + 1]])
            i += 1
        elif tok.startswith(("-D", "-U")):
            out.append(tok)
        elif any(tok.startswith(p) for p in iar_drop_prefixes):
            pass
        elif not tok.startswith("-"):
            # Drop positional source files (single-file or multi-file compilation --mfc)
            # and any leading compiler executable name.
            lower = tok.lower()
            base = posixpath.basename(lower.replace("\\", "/"))
            if lower.endswith(IAR_SOURCE_EXTENSIONS) or base.endswith(".exe") or base.startswith("icc"):
                pass
            elif i == 0:
                pass
            else:
                out.append(tok)
        else:
            out.append(tok)
        i += 1
    return out


def extract_flags_from_producer(
    producer: str,
    compiler_family: str,
    *,
    raw: bool = False,
) -> list[str]:
    """Extract compiler flags from a DW_AT_producer string."""
    if not producer:
        return []

    tokens = _split_command_tokens(producer)
    if not tokens:
        return []

    # Find the first token that looks like a CLI flag (starts with '-').
    start_idx = None
    for idx, tok in enumerate(tokens):
        if tok.startswith("-") and len(tok) > 1:
            start_idx = idx
            break

    if start_idx is None:
        return []

    raw_flags = tokens[start_idx:]
    if not raw and compiler_family in ("ghs", "armcc"):
        return translate_embedded_flags(raw_flags, compiler_family)
    return raw_flags


def translate_embedded_flags(flags: list[str], compiler_family: str) -> list[str]:
    """Translate common GHS / ARMCC flags to Clang-compatible equivalents."""
    out: list[str] = []
    i = 0
    while i < len(flags):
        tok = flags[i]
        # GHS / ARMCC standard flags
        if tok in ("-c99", "--c99"):
            out.append("-std=c99")
        elif tok in ("-c11", "--c11"):
            out.append("-std=c11")
        elif tok in ("-c90", "--c90", "-ansi"):
            out.append("-std=c90")
        elif tok == "--gnu":
            out.append("-std=gnu99")
        elif tok in ("--thumb", "-thumb"):
            out.append("-mthumb")
        elif tok in ("--arm", "-arm"):
            out.append("-marm")
        elif tok.startswith("-cpu="):
            out.append(f"-mcpu={tok.split('=', 1)[1]}")
        elif tok.startswith("--cpu="):
            out.append(f"-mcpu={tok.split('=', 1)[1]}")
        elif tok == "-cpu" and i + 1 < len(flags):
            out.append(f"-mcpu={flags[i + 1]}")
            i += 1
        elif tok == "-bsp" and i + 1 < len(flags):
            # GHS board support package flag — ignore for clangd
            i += 1
        elif tok.startswith("-I") or tok.startswith("-D") or tok.startswith("-U"):
            out.append(tok)
        elif tok.startswith("--preinclude="):
            out.extend(["-include", tok.split("=", 1)[1]])
        elif tok == "--preinclude" and i + 1 < len(flags):
            out.extend(["-include", flags[i + 1]])
            i += 1
        elif tok in ("-I", "-D", "-U") and i + 1 < len(flags):
            out.extend([tok, flags[i + 1]])
            i += 1
        else:
            out.append(tok)
        i += 1
    return out


def sanitize_flags_for_clangd(
    raw_flags: list[str],
    source_file: str | None = None,
) -> list[str]:
    """Filter out flags that break clangd and drop duplicate source filenames."""
    result: list[str] = []
    i = 0
    src_norm = os.path.basename(source_file) if source_file else ""
    while i < len(raw_flags):
        tok = raw_flags[i]
        if tok in DROP_WITH_ARG_FLAGS:
            i += 2
            continue
        if tok in DROP_EXACT_FLAGS:
            i += 1
            continue
        if any(tok.startswith(pref) for pref in DROP_PREFIX_FLAGS):
            i += 1
            continue
        if tok in KEEP_WITH_ARG_FLAGS:
            if i + 1 < len(raw_flags):
                result.extend([tok, raw_flags[i + 1]])
                i += 2
            else:
                i += 1
            continue
        # Drop stray positional source/object filenames (e.g. from Clang's full command line)
        if not tok.startswith("-"):
            if tok.endswith((".c", ".cc", ".cpp", ".cxx", ".o", ".obj", ".elf", ".out", ".axf")):
                i += 1
                continue
            if src_norm and os.path.basename(tok) == src_norm:
                i += 1
                continue
        result.append(tok)
        i += 1
    return result


def infer_include_dirs_from_cu(cu: CompileUnitInfo, root_dir: str | None = None) -> list[str]:
    """Infer candidate -I include directories from a CU's .debug_line header paths.

    When compiler flags were not embedded in the ELF, .debug_line still lists the
    directories containing every included header. We keep project-local header
    directories (excluding system / toolchain paths and the source file's own dir).
    """
    candidates: list[str] = []
    seen: set[str] = set()

    src_dir = posixpath.dirname(cu.full_source_path.replace("\\", "/"))
    norm_root = root_dir.replace("\\", "/").rstrip("/") if root_dir else ""
    norm_comp = cu.comp_dir.replace("\\", "/").rstrip("/") if cu.comp_dir else ""

    system_prefixes = (
        "/usr/include",
        "/usr/lib/",
        "/usr/arm-none-eabi/",
        "/usr/local/include",
        "/opt/",
        "/Library/",
    )

    def _maybe_add(d: str) -> None:
        d_norm = d.replace("\\", "/").rstrip("/")
        if not d_norm or d_norm == ".":
            return
        if any(d_norm.startswith(sp) for sp in system_prefixes):
            return
        if d_norm == src_dir:
            return
        # If root_dir or comp_dir is known, only include directories inside it (or relative)
        base = norm_root or norm_comp
        if base and d_norm.startswith("/") and not d_norm.startswith(base):
            return
        if d_norm not in seen:
            seen.add(d_norm)
            candidates.append(d_norm)

    # First check direct include_dirs from .debug_line
    for d in cu.include_dirs:
        if not d:
            continue
        if not d.startswith("/") and not (len(d) >= 2 and d[1] == ":") and norm_comp:
            d_abs = posixpath.normpath(posixpath.join(norm_comp, d))
        else:
            d_abs = d
        _maybe_add(d_abs)

    # Also check parent directories of header files (e.g. if a header is "include/hal/gpio.h",
    # both "include/hal" and its parent "include" may be needed when #include "hal/gpio.h" is used).
    for fpath in cu.included_files:
        fp = fpath.replace("\\", "/")
        if not fp.endswith((".h", ".hpp", ".hh", ".hxx", ".inc")):
            continue
        if any(fp.startswith(sp) for sp in system_prefixes):
            continue
        d = posixpath.dirname(fp)
        _maybe_add(d)
        parent = posixpath.dirname(d)
        base = norm_root or norm_comp
        if base and parent.startswith(base) and parent != base:
            _maybe_add(parent)

    return candidates


def merge_cu_flags(
    cu: CompileUnitInfo,
    report: ElfInspectionReport,
    *,
    fallback_flags: list[str] | None = None,
    extra_std: str | None = None,
    extra_defines: list[str] | None = None,
    extra_includes: list[str] | None = None,
    root_dir: str | None = None,
    infer_includes: bool = True,
    raw: bool = False,
) -> list[str]:
    """Build the final flag list for a compile unit.

    When raw=True, returns the extracted flags verbatim without vendor translation,
    clangd sanitization, inferred -I/-D/-std injection, or deduplication.
    """
    collected: list[str] = []

    # 1. Embedded flags from DW_AT_producer or per-file .comment (IAR)
    if cu.producer_has_flags:
        collected.extend(extract_flags_from_producer(cu.producer, cu.compiler_family, raw=raw))
    elif cu.comment_has_flags:
        collected.extend(extract_flags_from_comment_command(cu.comment_command_line, "iar", raw=raw))
    elif report.gcc_command_line:
        # 2. Fallback to ELF-wide .GCC.command.line section
        collected.extend(report.gcc_command_line)

    if raw:
        if fallback_flags:
            collected.extend(fallback_flags)
        if extra_std:
            collected.append(f"-std={extra_std}")
        if extra_includes:
            for inc in extra_includes:
                collected.append(f"-I{inc}")
        if extra_defines:
            for d in extra_defines:
                collected.append(d if d.startswith("-D") else f"-D{d}")
        return collected

    # 3. Macros from .debug_macro / .debug_macinfo (e.g. compiled with -g3 without recorded switches)
    if report.macro_defines and not cu.has_flags:
        for macro in report.macro_defines:
            collected.append(f"-D{macro}")

    # 4. Inferred include dirs from .debug_line when -I wasn't recorded in producer
    has_recorded_includes = any(f == "-I" or f.startswith("-I") for f in collected)
    if infer_includes and not has_recorded_includes:
        for inc_dir in infer_include_dirs_from_cu(cu, root_dir=root_dir):
            collected.append(f"-I{inc_dir}")

    # 5. User-supplied flags file (one flag per line)
    if fallback_flags:
        collected.extend(fallback_flags)

    # 6. Sanitize for clangd
    sanitized = sanitize_flags_for_clangd(collected, source_file=cu.name)

    # 7. Ensure C/C++ standard is present (explicit --std overrides or fills in missing standard)
    has_std = any(f.startswith("-std=") for f in sanitized)
    if extra_std:
        sanitized = [f for f in sanitized if not f.startswith("-std=")]
        sanitized.insert(0, f"-std={extra_std}")
    elif not has_std and cu.inferred_std:
        sanitized.insert(0, f"-std={cu.inferred_std}")

    # 8. Append explicit CLI -I and -D overrides
    if extra_includes:
        for inc in extra_includes:
            sanitized.append(f"-I{inc}")
    if extra_defines:
        for d in extra_defines:
            sanitized.append(d if d.startswith("-D") else f"-D{d}")

    return _deduplicate_flags(sanitized)


def _deduplicate_flags(flags: list[str]) -> list[str]:
    """Deduplicate identical flags while preserving order and flag+arg pairs."""
    out: list[str] = []
    seen_single: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok in KEEP_WITH_ARG_FLAGS and i + 1 < len(flags):
            pair = (tok, flags[i + 1])
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                out.extend([tok, flags[i + 1]])
            i += 2
        else:
            if tok not in seen_single:
                seen_single.add(tok)
                out.append(tok)
            i += 1
    return out
