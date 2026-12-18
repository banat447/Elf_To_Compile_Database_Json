"""Generate compile_commands.json and .clangd files from an ELF inspection report."""

from __future__ import annotations

import json
import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .elf_inspector import CompileUnitInfo, ElfInspectionReport, _is_abs_any_os
from .flag_extractor import load_flags_file, merge_cu_flags


# Compiler-specific flags that clangd should remove via .clangd CompileFlags.Remove
COMPILER_REMOVE_PATTERNS: dict[str, list[str]] = {
    "gcc": [
        "-fconserve-stack",
        "-fno-var-tracking-assignments",
        "-frecord-gcc-switches",
        "-grecord-gcc-switches",
        "-specs=*",
        "--specs=*",
    ],
    "ghs": [
        "-G",
        "-bsp",
        "-cpu=*",
        "-dual_debug",
        "-dwarf*",
        "-gnu_asm",
        "-no_commons",
        "-Ogeneral",
        "-Ospeed",
        "-Osize",
        "-Ospace",
        "-sda=*",
        "-shorten_loads",
        "-v800*",
    ],
    "armcc": [
        "--apcs=*",
        "--cpu=*",
        "--c99",
        "--gnu",
        "--split_sections",
        "--diag_suppress=*",
        "--library_type=*",
    ],
    "iar": [
        "-e",
        "-r",
        "-O*",
        "--cpu=*",
        "--fpu=*",
        "--endian=*",
        "--c++",
        "--libc++",
        "--mfc",
        "--discard_unused_publics",
        "--dependencies*",
        "--preprocess*",
        "--predef_macros*",
        "--output*",
        "--silent",
        "--no_*",
        "--dlib_config*",
        "--diag_*",
        "--use_c++_inline",
    ],
    "clang": [],
    "armclang": [],
}

# IAR C/C++ language extension keywords & intrinsic stubs so upstream clangd can
# parse real IAR firmware files without choking on non-standard qualifiers.
IAR_CLANGD_STUBS: list[str] = [
    "-D__IAR_CLANGD__",
    "-D__ALIGNOF__=__alignof__",
    "-D__absolute=",
    "-D__arm=",
    "-D__code=",
    "-D__constrange(a,...)=",
    "-D__data=",
    "-D__inited=",
    "-D__inline=inline",
    "-D__inline__=inline",
    "-D__interwork=",
    "-D__intrinsic=",
    "-D__monitor=",
    "-D__naked=",
    "-D__nested=",
    "-D__no_alloc=",
    "-D__no_alloc16=",
    "-D__no_init=",
    "-D__no_scratch=",
    "-D__noreturn=",
    "-D__nounwind=",
    "-D__out_of_image=",
    "-D__packed=",
    "-D__pcrel=",
    "-D__ramfunc=",
    "-D__ro_placement=",
    "-D__root=",
    "-D__spec_string=",
    "-D__stackless=",
    "-D__swi=",
    "-D__task=",
    "-D__thumb=",
    "-D__weak=",
    "-D__section_begin(...)=((void *)0)",
    "-D__section_end(...)=((void *)0)",
    "-D__section_size(...)=0",
    "-D__segment_begin(...)=((void *)0)",
    "-D__segment_end(...)=((void *)0)",
    "-D__segment_size(...)=0",
    "-D__sfb(...)=((void *)0)",
    "-D__sfe(...)=((void *)0)",
    "-D__sfs(...)=0",
    "-D__INTADDR__(...)=((unsigned int)0)",
    "-D__get_SP()=0",
    "-D__get_PC()=0",
    "-D__iar_atomic_init(Ty0,Ty1)=",
    "-D__iar_atomic_load(Ty0,Ty1)=0",
    "-D__iar_atomic_exchange(Ty0,Ty1,Ty2)=0",
    "-D__iar_atomic_compare_exchange_strong(Ty0,Ty1,Ty2,Ty3,Ty4)=0",
    "-D__iar_atomic_compare_exchange_weak(Ty0,Ty1,Ty2,Ty3,Ty4)=0",
    "-D__iar_atomic_fetch_add(...)=0",
    "-D__iar_atomic_fetch_sub(...)=0",
    "-D__iar_atomic_fetch_or(...)=0",
    "-D__iar_atomic_fetch_xor(...)=0",
    "-D__iar_atomic_fetch_and(...)=0",
    "-D__aeabi_memclr(Ty0,Ty1)=",
    "-D__aeabi_memcpy(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memmove(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memset(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memclr4(Ty0,Ty1)=",
    "-D__aeabi_memcpy4(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memmove4(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memset4(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memclr8(Ty0,Ty1)=",
    "-D__aeabi_memcpy8(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memmove8(Ty0,Ty1,Ty2)=",
    "-D__aeabi_memset8(Ty0,Ty1,Ty2)=",
    "-Dtypeof(Ty0)=__typeof__(Ty0)",
]


@dataclass
class GenerateOptions:
    """Configuration for generating compile_commands.json and .clangd."""

    output_dir: Path = field(default_factory=lambda: Path("."))
    flags_file: Path | None = None
    root_dir: Path | None = None
    strip_prefix: str | None = None
    std: str | None = None
    defines: list[str] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    system_includes: list[str] = field(default_factory=list)
    ignore_clang_headers: bool = False
    predef_macros: Path | None = None
    target: str | None = None
    compiler: str | None = None
    include_runtime: bool = False
    write_clangd: bool = True
    infer_includes: bool = True
    raw: bool = False


def _normalize_path(path: str) -> str:
    """Normalize any POSIX/Windows/mixed path cleanly for clangd.

    - Converts backslashes to forward slashes and collapses doubled slashes
      (preserving leading '//' for UNC paths).
    - Lowercases Windows drive letters (e.g. 'C:/...' -> 'c:/...') to avoid
      case-mismatch bugs in VS Code / clangd compilation database lookups.
    - Strips trailing slashes (except root '/' or 'c:/').
    """
    if not path:
        return path
    p = path.replace("\\", "/")
    is_unc = p.startswith("//")
    # Collapse repeated slashes
    while "//" in p:
        p = p.replace("//", "/")
    if is_unc:
        p = "/" + p
    # Lowercase Windows drive letter: C:/... -> c:/...
    if len(p) >= 2 and p[1] == ":" and p[0].isalpha():
        p = p[0].lower() + p[1:]
    # Strip trailing slash unless it's root "/" or drive root "c:/"
    if len(p) > 1 and p.endswith("/") and not (len(p) == 3 and p[1] == ":"):
        p = p.rstrip("/")
    return p


def _normalize_path_flags(flags: list[str]) -> list[str]:
    """Normalize path separators and drive letters on path-bearing compiler flags."""
    path_arg_flags = {"-I", "-isystem", "-iquote", "-idirafter", "-include", "-imacros", "--sysroot"}
    path_prefixes = ("-I", "-isystem", "-iquote", "-idirafter", "--sysroot=")
    out: list[str] = []
    i = 0
    while i < len(flags):
        tok = flags[i]
        if tok in path_arg_flags and i + 1 < len(flags):
            out.extend([tok, _normalize_path(flags[i + 1])])
            i += 2
            continue
        matched = False
        for pref in path_prefixes:
            if tok.startswith(pref) and len(tok) > len(pref):
                out.append(pref + _normalize_path(tok[len(pref):]))
                matched = True
                break
        if not matched:
            out.append(tok)
        i += 1
    return out


def _remap_path(path: str, strip_prefix: str | None, root_dir: Path | None) -> str:
    """Optionally remap a build-machine path prefix to the local root_dir."""
    if not path:
        return path
    norm = _normalize_path(path)
    if strip_prefix and root_dir:
        pref = _normalize_path(strip_prefix)
        if norm.lower().startswith(pref.lower() + "/") or norm.lower() == pref.lower():
            rel = norm[len(pref):].lstrip("/")
            return str((root_dir / rel).resolve())
    return path


def _resolve_cu_paths(
    cu: CompileUnitInfo,
    root_dir: Path | None,
    strip_prefix: str | None,
) -> tuple[str, str]:
    """Return (directory, file) for a compile unit."""
    raw_file = cu.full_source_path
    file_path = _remap_path(raw_file, strip_prefix, root_dir)

    directory = _remap_path(cu.comp_dir, strip_prefix, root_dir) if cu.comp_dir else ""
    if not directory and root_dir:
        directory = str(root_dir.resolve())
    elif not directory:
        # Compilers like IAR often leave DW_AT_comp_dir empty and store full paths in DW_AT_name.
        if "\\" in file_path and "/" not in file_path:
            directory = file_path.rsplit("\\", 1)[0]
        elif "/" in file_path:
            directory = posixpath.dirname(file_path)
        else:
            directory = str(Path.cwd())

    if not _is_abs_any_os(file_path):
        file_path = os.path.normpath(os.path.join(directory, file_path))

    return directory, file_path


def _is_cross_target(report: ElfInspectionReport, target: str) -> bool:
    """Return True when the ELF target differs from typical host x86_64/i386."""
    return report.machine not in ("EM_X86_64", "EM_386") or "none" in target or "arm" in target


def _default_raw_compiler(report: ElfInspectionReport, cu: CompileUnitInfo | None = None) -> str:
    """Pick a sensible compiler driver name for --raw output based on detected family."""
    if cu is not None and cu.comment_has_flags and not cu.producer_has_flags:
        fam = "iar"
    elif cu is not None and cu.compiler_family != "unknown":
        fam = cu.compiler_family
    else:
        fam = report.compiler_families[0] if report.compiler_families else "unknown"
    if fam == "iar":
        return "iccarm"
    if fam == "gcc":
        return "arm-none-eabi-gcc" if report.machine in ("EM_ARM", "EM_AARCH64") else "gcc"
    if fam == "clang":
        return "clang"
    if fam == "armclang":
        return "armclang"
    if fam == "armcc":
        return "armcc"
    if fam == "ghs":
        if report.machine in ("EM_ARM", "EM_AARCH64"):
            return "ccarm"
        if "PPC" in report.machine:
            return "ccppc"
        return "cc"
    if fam == "ti":
        return "tiarmclang" if any("clang" in c.lower() for c in report.comments) else "armcl"
    return "cc"


def build_compile_commands(
    report: ElfInspectionReport,
    options: GenerateOptions,
) -> list[dict[str, Any]]:
    """Build compile_commands.json entries from an ElfInspectionReport."""
    fallback_flags: list[str] = []
    if options.flags_file is not None:
        fallback_flags = load_flags_file(options.flags_file)

    cus = report.compile_units if options.include_runtime else report.user_compile_units
    root_str = str(options.root_dir.resolve()) if options.root_dir else None

    target = options.target or report.inferred_target
    cross = _is_cross_target(report, target)

    entries: list[dict[str, Any]] = []
    seen_files: set[str] = set()

    for cu in cus:
        if not cu.name:
            continue
        directory, file_path = _resolve_cu_paths(cu, options.root_dir, options.strip_prefix)
        file_key = _normalize_path(file_path).lower()
        if file_key in seen_files:
            continue
        seen_files.add(file_key)

        compiler = options.compiler or (_default_raw_compiler(report, cu) if options.raw else "clang")

        flags = merge_cu_flags(
            cu,
            report,
            fallback_flags=fallback_flags,
            extra_std=options.std,
            extra_defines=options.defines,
            extra_includes=options.includes,
            root_dir=root_str,
            infer_includes=options.infer_includes,
            raw=options.raw,
        )

        if options.raw:
            arguments = [compiler, *flags]
            file_norm_lower = _normalize_path(file_path).lower()
            raw_norm_lower = _normalize_path(cu.full_source_path).lower()
            has_source_arg = any(
                _normalize_path(tok).lower() in (file_norm_lower, raw_norm_lower)
                for tok in flags
            )
            if not has_source_arg:
                arguments.extend(["-c", file_path])
            entries.append(
                {
                    "directory": directory,
                    "file": file_path,
                    "arguments": arguments,
                }
            )
            continue

        # Remap any -I paths if strip_prefix was provided
        if options.strip_prefix and options.root_dir:
            remapped_flags: list[str] = []
            i = 0
            while i < len(flags):
                tok = flags[i]
                if tok.startswith("-I") and len(tok) > 2:
                    remapped_flags.append("-I" + _remap_path(tok[2:], options.strip_prefix, options.root_dir))
                elif tok == "-I" and i + 1 < len(flags):
                    remapped_flags.extend(["-I", _remap_path(flags[i + 1], options.strip_prefix, options.root_dir)])
                    i += 1
                else:
                    remapped_flags.append(tok)
                i += 1
            flags = remapped_flags

        flags = _normalize_path_flags(flags)
        directory = _normalize_path(directory)
        file_path = _normalize_path(file_path)

        arguments = [compiler]
        if cross and not any(a.startswith("--target") or a == "-target" for a in flags):
            arguments.append(f"--target={target}")
        arguments.extend(flags)
        arguments.extend(["-c", file_path])

        entries.append(
            {
                "directory": directory,
                "file": file_path,
                "arguments": arguments,
            }
        )

    return entries


def _yaml_quote(value: str) -> str:
    """Quote a YAML scalar safely (especially Windows paths or strings with colons/stars)."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _is_arm_target(report: ElfInspectionReport, target: str) -> bool:
    """Return True when the ELF or target triple is ARM / AArch64."""
    return report.machine in ("EM_ARM", "EM_AARCH64") or "arm" in target.lower() or "aarch64" in target.lower()


def _is_iar_report(report: ElfInspectionReport) -> bool:
    """Return True when IAR compiler artifacts were detected in the ELF."""
    return (
        "iar" in report.compiler_families
        or ".comment (IAR)" in report.flag_sources
        or ".iar.rtmodel" in report.notable_sections
    )


def _infer_project_c_std(report: ElfInspectionReport, options: GenerateOptions) -> str | None:
    if options.std:
        return options.std
    for cu in report.user_compile_units:
        if cu.language == "c" and cu.inferred_std:
            return cu.inferred_std
    return None


def build_clangd_config(
    report: ElfInspectionReport,
    options: GenerateOptions,
    *,
    compile_db_dir: Path | None = None,
) -> str:
    """Render a .clangd YAML file tailored to the ELF target and system header settings."""
    target = options.target or report.inferred_target
    cross = _is_cross_target(report, target)
    is_arm = _is_arm_target(report, target)
    is_iar = _is_iar_report(report)

    add_flags: list[str] = []
    if cross:
        add_flags.append(f"--target={target}")

    # Mandatory ARM defaults: char is unsigned on ARM EABI, avoid false-positive
    # unaligned-access warnings on Cortex-M, and don't stop after 19 errors.
    if is_arm:
        add_flags.append("-funsigned-char")
        add_flags.append("-Wno-unaligned-access")
        add_flags.append("-ferror-limit=0")

    # When a compiler predefined-macros header is provided (e.g. from
    # `iccarm --predef_macros c_macros.h` or `arm-none-eabi-gcc -dM -E`),
    # undefine host/Clang built-in macros so headers don't take the wrong #ifdef branch.
    if options.predef_macros is not None:
        add_flags.append("-undef")

    # When system headers are explicitly provided or user asks to ignore Clang's host headers,
    # pass -nostdinc so clangd does not pull in host / built-in Clang headers by mistake.
    if options.ignore_clang_headers or options.system_includes:
        add_flags.append("-nostdinc")

    for sys_inc in options.system_includes:
        add_flags.append("-isystem")
        add_flags.append(_normalize_path(str(sys_inc)))

    if options.predef_macros is not None:
        add_flags.append("-include")
        add_flags.append(_normalize_path(str(options.predef_macros)))

    if is_iar:
        add_flags.extend(IAR_CLANGD_STUBS)

    remove_flags: list[str] = []
    seen_rm: set[str] = set()
    families_for_remove = list(report.compiler_families)
    if is_iar and "iar" not in families_for_remove:
        families_for_remove.append("iar")
    for fam in families_for_remove:
        for pat in COMPILER_REMOVE_PATTERNS.get(fam, []):
            if pat not in seen_rm:
                seen_rm.add(pat)
                remove_flags.append(pat)

    lines: list[str] = [
        "# Generated by e2cj",
        f"# Source ELF: {Path(report.elf_path).name} ({report.machine}, {report.bits}-bit, {report.endian}-endian)",
        f"# Detected compiler(s): {', '.join(report.compiler_families)}",
        "CompileFlags:",
    ]

    if compile_db_dir is not None:
        lines.append(f"  CompilationDatabase: {_yaml_quote(_normalize_path(str(compile_db_dir)))}")

    if add_flags:
        lines.append("  Add:")
        for flag in add_flags:
            lines.append(f"    - {_yaml_quote(flag)}")

    if remove_flags:
        lines.append("  Remove:")
        for pat in remove_flags:
            lines.append(f"    - {_yaml_quote(pat)}")

    lines.extend(
        [
            "",
            "Index:",
            "  Background: Build",
            "  StandardLibrary: No",
            "",
            "Diagnostics:",
            "  Suppress: [drv_unknown_argument]",
            "",
            "InlayHints:",
            "  Enabled: Yes",
            "  ParameterNames: Yes",
            "  DeducedTypes: Yes",
            "  DefaultArguments: Yes",
            "  Designators: Yes",
        ]
    )

    # Ensure standalone .h files are parsed as C (instead of clangd's C++ default)
    c_std = _infer_project_c_std(report, options)
    has_c_units = any(cu.language == "c" for cu in report.user_compile_units) or not report.user_compile_units
    if has_c_units:
        lines.extend(
            [
                "",
                "---",
                "If:",
                r"  PathMatch: [.*\.(c|h)$]",
                "CompileFlags:",
                "  Add:",
                '    - "-xc"',
            ]
        )
        if c_std:
            lines.append(f'    - "-std={c_std}"')

    lines.append("")
    return "\n".join(lines)


def generate_outputs(
    report: ElfInspectionReport,
    options: GenerateOptions,
) -> tuple[Path, Path | None, list[dict[str, Any]]]:
    """Write compile_commands.json (and optionally .clangd) to options.output_dir."""
    out_dir = options.output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    entries = build_compile_commands(report, options)
    cc_path = out_dir / "compile_commands.json"
    with open(cc_path, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2)
        f.write("\n")

    clangd_path: Path | None = None
    if options.write_clangd and not options.raw:
        clangd_text = build_clangd_config(report, options)
        clangd_path = out_dir / ".clangd"
        with open(clangd_path, "w", encoding="utf-8") as f:
            f.write(clangd_text)

    return cc_path, clangd_path, entries
