"""Command-line interface for elf2cc."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .elf_inspector import ElfInspectionReport, inspect_elf
from .flag_extractor import extract_flags_from_comment_command, extract_flags_from_producer
from .generator import GenerateOptions, generate_outputs


def _print_check_report(report: ElfInspectionReport, verbose: bool = False) -> None:
    status_banner = {
        "full": "YES (compilation flags embedded)",
        "partial": "PARTIAL (no full CLI flags, but debug headers/macros found)",
        "none": "NO (no compilation flags found)",
    }[report.flag_status]

    print(f"ELF File:          {report.elf_path}")
    print(f"Architecture:      {report.machine} ({report.bits}-bit, {report.endian}-endian)")
    print(f"Inferred Target:   {report.inferred_target}")
    print(f"Compiler(s):       {', '.join(report.compiler_families)}")
    print(f"Has DWARF Info:    {'Yes' if report.has_dwarf else 'No'}")
    print(f"Embedded Flags:    {status_banner}")
    print(f"Flag Sources:      {', '.join(report.flag_sources) if report.flag_sources else 'none'}")
    print(f"Notable Sections:  {', '.join(report.notable_sections) if report.notable_sections else 'none'}")
    print(
        f"Compile Units:     {len(report.user_compile_units)} user "
        f"/ {len(report.compile_units)} total"
    )

    if report.gcc_command_line:
        print(f".GCC.command.line: {' '.join(report.gcc_command_line)}")
    if report.macro_defines:
        preview = ", ".join(report.macro_defines[:8])
        extra = f" (+{len(report.macro_defines) - 8} more)" if len(report.macro_defines) > 8 else ""
        print(f"Macro Defines:     {preview}{extra}")

    if report.user_compile_units:
        print("\nUser Compile Units:")
        for cu in report.user_compile_units:
            std_str = cu.inferred_std or "unknown"
            flags_mark = "flags=YES" if cu.has_flags else "flags=NO"
            print(
                f"  - {cu.full_source_path}  "
                f"[DWARF v{cu.dwarf_version}, {cu.compiler_family}, std={std_str}, {flags_mark}]"
            )
            if verbose:
                print(f"      comp_dir:     {cu.comp_dir}")
                print(f"      producer:     {cu.producer}")
                if cu.producer_has_flags:
                    extracted = extract_flags_from_producer(cu.producer, cu.compiler_family)
                    print(f"      parsed flags: {' '.join(extracted)}")
                if cu.comment_has_flags:
                    extracted = extract_flags_from_comment_command(cu.comment_command_line, "iar")
                    print(f"      .comment cmd: {cu.comment_command_line}")
                    print(f"      parsed flags: {' '.join(extracted)}")
                if cu.include_dirs:
                    print(f"      debug_line I: {', '.join(cu.include_dirs)}")

    if report.warnings:
        print("\nWarnings:")
        for w in report.warnings:
            print(f"  ! {w}")

    print("\nRecommendation:")
    if not report.has_dwarf:
        print("  Rebuild with debug info (-g / -G -dwarf4) or provide an unstripped ELF.")
    elif report.flag_status == "full":
        print("  Embedded flags detected! You can run `e2cj generate <elf>` directly.")
    else:
        print(
            "  Compilation flags are not embedded in this ELF. "
            "Pass `--flags-file <flags.txt>` (and `--std c99` if needed) to `e2cj generate`."
        )


def _cmd_check(args: argparse.Namespace) -> int:
    report = inspect_elf(args.elf)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _print_check_report(report, verbose=args.verbose)
    return 0 if report.has_embedded_flags else (2 if not report.has_dwarf else 1)


def _cmd_generate(args: argparse.Namespace) -> int:
    report = inspect_elf(args.elf)
    if not report.has_dwarf:
        print(f"Error: {args.elf} has no DWARF debug info; cannot extract compile units.", file=sys.stderr)
        return 2

    options = GenerateOptions(
        output_dir=Path(args.output),
        flags_file=Path(args.flags_file) if args.flags_file else None,
        root_dir=Path(args.root) if args.root else None,
        strip_prefix=args.strip_prefix,
        std=args.std,
        defines=args.define or [],
        includes=args.include or [],
        system_includes=args.system_include or [],
        ignore_clang_headers=args.ignore_clang_headers,
        predef_macros=Path(args.predef_macros) if args.predef_macros else None,
        target=args.target,
        compiler=args.compiler,
        include_runtime=args.include_runtime,
        write_clangd=not args.no_clangd and not args.raw,
        infer_includes=not args.no_infer_includes,
        raw=args.raw,
    )

    cc_path, clangd_path, entries = generate_outputs(report, options)
    if args.raw:
        print(f"Wrote {len(entries)} raw compile command(s) to {cc_path}")
    else:
        print(f"Wrote {len(entries)} compile unit(s) to {cc_path}")
    if clangd_path is not None:
        print(f"Wrote clangd config to {clangd_path}")
    if not report.has_embedded_flags and not options.flags_file:
        print(
            "Note: ELF did not contain full compiler flags; consider passing --flags-file "
            "or --std/-D/-I if clangd reports missing macros or headers."
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="e2cj",
        description="Inspect ELF debug info and generate clangd-ready compile_commands.json and .clangd.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser(
        "check",
        help="Check whether an ELF file contains DWARF debug info and embedded compiler flags.",
    )
    p_check.add_argument("elf", help="Path to the ELF file")
    p_check.add_argument("--json", action="store_true", help="Output report as JSON")
    p_check.add_argument("-v", "--verbose", action="store_true", help="Show full producer strings and extracted flags")
    p_check.set_defaults(func=_cmd_check)

    p_gen = sub.add_parser(
        "generate",
        help="Generate compile_commands.json and .clangd from an ELF file.",
    )
    p_gen.add_argument("elf", help="Path to the ELF file")
    p_gen.add_argument("-o", "--output", default=".", help="Output directory (default: current directory)")
    p_gen.add_argument(
        "--flags-file",
        help="Text file containing fallback/extra compiler flags, one per line",
    )
    p_gen.add_argument("--root", help="Project root directory for resolving/remapping paths")
    p_gen.add_argument(
        "--strip-prefix",
        help="Old build-machine path prefix in the ELF to remap to --root",
    )
    p_gen.add_argument("--std", help="Force or supply C/C++ standard (e.g. c99, gnu99, c11)")
    p_gen.add_argument(
        "-D", "--define", action="append", metavar="MACRO[=VAL]",
        help="Additional preprocessor define (repeatable)",
    )
    p_gen.add_argument(
        "-I", "--include", action="append", metavar="DIR",
        help="Additional include directory (repeatable)",
    )
    p_gen.add_argument(
        "--system-include", action="append", metavar="DIR",
        help="Target system header directory (adds -isystem and -nostdinc to .clangd; repeatable)",
    )
    p_gen.add_argument(
        "--ignore-clang-headers", action="store_true",
        help="Add -nostdinc to .clangd so host/Clang system headers are ignored",
    )
    p_gen.add_argument(
        "--predef-macros",
        metavar="FILE",
        help="Compiler predefined macros header (e.g. from `iccarm --predef_macros c_macros.h`); adds -undef and -include to .clangd",
    )
    p_gen.add_argument("--target", help="Override inferred Clang target triple (e.g. arm-none-eabi)")
    p_gen.add_argument(
        "--compiler",
        default=None,
        help="Compiler name in compile_commands.json (default: clang, or detected driver with --raw)",
    )
    p_gen.add_argument("--include-runtime", action="store_true", help="Include CRT/stdlib compile units")
    p_gen.add_argument("--no-clangd", action="store_true", help="Do not write .clangd")
    p_gen.add_argument("--no-infer-includes", action="store_true", help="Do not infer -I dirs from .debug_line")
    p_gen.add_argument(
        "--raw",
        action="store_true",
        help=(
            "Output raw extracted compiler commands to compile_commands.json without clangd "
            "translation, filtering, or .clangd generation (some flags such as optimization "
            "flags may be absent if the compiler did not record them)"
        ),
    )
    p_gen.set_defaults(func=_cmd_generate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
