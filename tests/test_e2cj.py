"""End-to-end tests for e2cj against synthetic GCC, Clang, ARM, and IAR-format ELF fixtures."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from e2cj.cli import main as cli_main
from e2cj.elf_inspector import _extract_iar_source_paths, _parse_iar_comment_entries, inspect_elf
from e2cj.flag_extractor import (
    extract_flags_from_comment_command,
    load_flags_file,
    translate_embedded_flags,
    translate_iar_flags,
)
from e2cj.generator import GenerateOptions, generate_outputs

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "sample_c_project"
BUILD_DIR = SAMPLE_DIR / "build"


def _require_sample(name: str) -> Path:
    path = BUILD_DIR / name
    if not path.exists():
        pytest.skip(f"Sample ELF {name} not built; run examples/sample_c_project/build_samples.sh")
    return path


def _extract_flag_set(arguments: list[str]) -> tuple[set[str], set[str], set[str]]:
    """Return (defines, include_dirs_basenames, stds) from an arguments list."""
    defines: set[str] = set()
    includes: set[str] = set()
    stds: set[str] = set()
    i = 0
    while i < len(arguments):
        tok = arguments[i]
        if tok == "-D" and i + 1 < len(arguments):
            defines.add(arguments[i + 1])
            i += 2
            continue
        if tok.startswith("-D") and len(tok) > 2:
            defines.add(tok[2:])
        elif tok == "-I" and i + 1 < len(arguments):
            includes.add(Path(arguments[i + 1]).name)
            i += 2
            continue
        elif tok.startswith("-I") and len(tok) > 2:
            includes.add(Path(tok[2:]).name)
        elif tok.startswith("-std="):
            stds.add(tok.split("=", 1)[1])
        i += 1
    return defines, includes, stds


def test_check_clang_with_flags() -> None:
    elf = _require_sample("clang_with_flags.elf")
    report = inspect_elf(elf)
    assert report.has_dwarf is True
    assert report.has_embedded_flags is True
    assert report.flag_status == "full"
    assert "DW_AT_producer" in report.flag_sources
    assert "clang" in report.compiler_families
    assert len(report.user_compile_units) == 2


def test_check_clang_no_flags() -> None:
    elf = _require_sample("clang_no_flags.elf")
    report = inspect_elf(elf)
    assert report.has_dwarf is True
    assert report.has_embedded_flags is False
    assert report.flag_status == "partial"
    assert len(report.user_compile_units) == 2


def test_check_gcc_g3_macros() -> None:
    elf = _require_sample("gcc_g3_macros.elf")
    report = inspect_elf(elf)
    assert report.has_dwarf is True
    assert report.has_embedded_flags is False
    assert ".debug_macro" in report.flag_sources
    assert "BOARD_REV=2" in report.macro_defines
    assert "SYSTEM_CLOCK_HZ=72000000UL" in report.macro_defines


def test_check_arm_gcc_with_and_without_flags() -> None:
    elf_with = _require_sample("arm_gcc_with_flags.elf")
    rep_with = inspect_elf(elf_with)
    assert rep_with.machine == "EM_ARM"
    assert rep_with.bits == 32
    assert rep_with.inferred_target == "arm-none-eabi"
    assert rep_with.has_embedded_flags is True
    assert len(rep_with.user_compile_units) == 2

    elf_no = _require_sample("arm_gcc_no_flags.elf")
    rep_no = inspect_elf(elf_no)
    assert rep_no.machine == "EM_ARM"
    assert rep_no.has_embedded_flags is False
    assert len(rep_no.user_compile_units) == 2


def test_check_stripped_elf() -> None:
    elf = _require_sample("stripped.elf")
    report = inspect_elf(elf)
    assert report.has_dwarf is False
    assert report.has_embedded_flags is False
    assert report.flag_status == "none"
    assert cli_main(["check", str(elf)]) == 2


def test_generate_clang_with_flags_matches_ground_truth(tmp_path: Path) -> None:
    elf = _require_sample("clang_with_flags.elf")
    gt_path = _require_sample("clang_compile_commands.json")
    gt_entries = json.loads(gt_path.read_text(encoding="utf-8"))

    report = inspect_elf(elf)
    cc_path, clangd_path, entries = generate_outputs(
        report,
        GenerateOptions(output_dir=tmp_path, root_dir=SAMPLE_DIR),
    )

    assert cc_path.exists()
    assert clangd_path is not None and clangd_path.exists()
    assert len(entries) == len(gt_entries)

    gt_by_file = {Path(e["file"]).resolve(): e for e in gt_entries}
    for entry in entries:
        src = Path(entry["file"]).resolve()
        assert src in gt_by_file
        gen_defs, gen_incs, gen_stds = _extract_flag_set(entry["arguments"])
        gt_defs, gt_incs, gt_stds = _extract_flag_set(gt_by_file[src]["arguments"])
        assert gen_defs == gt_defs
        assert gen_incs == gt_incs
        assert gen_stds == gt_stds


def test_generate_arm_no_flags_with_flags_file_and_system_headers(tmp_path: Path) -> None:
    elf = _require_sample("arm_gcc_no_flags.elf")
    gt_path = _require_sample("arm_gcc_compile_commands.json")
    gt_entries = json.loads(gt_path.read_text(encoding="utf-8"))

    arm_sys_inc = Path("/usr/arm-none-eabi/include")
    report = inspect_elf(elf)
    cc_path, clangd_path, entries = generate_outputs(
        report,
        GenerateOptions(
            output_dir=tmp_path,
            flags_file=SAMPLE_DIR / "flags.txt",
            root_dir=SAMPLE_DIR,
            std="c99",
            defines=["EXTRA_FLAG=1"],
            system_includes=[str(arm_sys_inc)],
        ),
    )

    assert cc_path.exists()
    assert clangd_path is not None and clangd_path.exists()
    clangd_text = clangd_path.read_text(encoding="utf-8")
    assert "--target=arm-none-eabi" in clangd_text
    assert "-nostdinc" in clangd_text
    assert str(arm_sys_inc) in clangd_text

    assert len(entries) == len(gt_entries)
    for entry in entries:
        defs, incs, stds = _extract_flag_set(entry["arguments"])
        assert "BOARD_REV=2" in defs
        assert "SYSTEM_CLOCK_HZ=72000000UL" in defs
        assert "EXTRA_FLAG=1" in defs
        assert "include" in incs
        assert "c99" in stds
        assert "--target=arm-none-eabi" in entry["arguments"]


def test_strip_prefix_path_remapping(tmp_path: Path) -> None:
    elf = _require_sample("clang_with_flags.elf")
    report = inspect_elf(elf)
    fake_local_root = tmp_path / "remapped_proj"
    fake_local_root.mkdir()

    _, _, entries = generate_outputs(
        report,
        GenerateOptions(
            output_dir=tmp_path,
            root_dir=fake_local_root,
            strip_prefix=str(SAMPLE_DIR),
        ),
    )

    for entry in entries:
        assert str(fake_local_root.resolve()) in entry["file"]
        assert str(fake_local_root.resolve()) in entry["directory"]


def test_load_flags_file_and_embedded_flag_translation(tmp_path: Path) -> None:
    flags_txt = tmp_path / "flags.txt"
    flags_txt.write_text(
        "# comment\n// another comment\n\n-std=c99\n-DFOO=1\n-I \"path/with spaces\"\n",
        encoding="utf-8",
    )
    loaded = load_flags_file(flags_txt)
    assert loaded == ["-std=c99", "-DFOO=1", "-I", "path/with spaces"]

    ghs_translated = translate_embedded_flags(
        ["-c99", "-cpu=cortexm4", "-thumb", "-bsp", "simarm", "-Iinc", "-DTEST=1"],
        "ghs",
    )
    assert ghs_translated == ["-std=c99", "-mcpu=cortexm4", "-mthumb", "-Iinc", "-DTEST=1"]


@pytest.mark.skipif(shutil.which("clangd") is None, reason="clangd not installed")
def test_clangd_check_arm_generated_database(tmp_path: Path) -> None:
    elf = _require_sample("arm_gcc_no_flags.elf")
    arm_sys_inc = Path("/usr/arm-none-eabi/include")
    if not arm_sys_inc.exists():
        pytest.skip("arm-none-eabi-newlib headers not installed")

    # Place .clangd and compile_commands.json in a temp copy of the project so clangd picks up .clangd
    proj_copy = tmp_path / "proj"
    shutil.copytree(SAMPLE_DIR / "src", proj_copy / "src")
    shutil.copytree(SAMPLE_DIR / "include", proj_copy / "include")

    report = inspect_elf(elf)
    generate_outputs(
        report,
        GenerateOptions(
            output_dir=proj_copy,
            flags_file=SAMPLE_DIR / "flags.txt",
            root_dir=proj_copy,
            strip_prefix=str(SAMPLE_DIR),
            system_includes=[str(arm_sys_inc)],
        ),
    )

    res = subprocess.run(
        [
            "clangd",
            f"--compile-commands-dir={proj_copy}",
            f"--check={proj_copy / 'src' / 'main.c'}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"clangd --check failed:\n{combined}"
    assert "0 errors" in combined or "All checks completed, 0 errors" in combined, combined


def test_iar_comment_elf_check_and_generate(tmp_path: Path) -> None:
    elf = _require_sample("iar_mock_with_comment.elf")
    report = inspect_elf(elf)
    assert report.machine == "EM_ARM"
    assert report.has_dwarf is True
    assert report.has_embedded_flags is True
    assert report.flag_status == "full"
    assert ".comment (IAR)" in report.flag_sources
    assert ".iar.rtmodel" in report.notable_sections
    assert len(report.user_compile_units) == 2

    cc_path, clangd_path, entries = generate_outputs(
        report,
        GenerateOptions(output_dir=tmp_path, ignore_clang_headers=True),
    )
    assert cc_path.exists()
    assert clangd_path is not None and clangd_path.exists()
    assert len(entries) == 2

    for entry in entries:
        args = entry["arguments"]
        assert "--target=arm-none-eabi" in args
        assert "-std=c99" in args
        assert "-mcpu=cortex-m4" in args
        assert "-mlittle-endian" in args
        assert "-mfloat-abi=soft" in args
        defs, _, _ = _extract_flag_set(args)
        assert "BOARD_REV=2" in defs
        assert "SYSTEM_CLOCK_HZ=72000000UL" in defs
        assert "--no_clustering" not in args
        assert "--dlib_config" not in args
        assert "-Oh" not in args


def test_iar_flag_translation_unit() -> None:
    translated = translate_iar_flags(
        [
            "-D",
            "FOO=1",
            "--cpu=Cortex-M4",
            "--fpu=VFPv4_sp",
            "--endian=little",
            "--dlib_config",
            r"C:\iar\DLib_Config_Normal.h",
            "-I",
            r"C:\proj\inc\\",
            "-e",
            "-Ohz",
            "--no_cse",
            "--preinclude",
            "pre.h",
        ]
    )
    assert translated == [
        "-D",
        "FOO=1",
        "-mcpu=cortex-m4",
        "-mfpu=fpv4-sp-d16",
        "-mfloat-abi=hard",
        "-mlittle-endian",
        "-I",
        r"C:\proj\inc",
        "-include",
        "pre.h",
    ]


@pytest.mark.skipif(shutil.which("clangd") is None, reason="clangd not installed")
def test_clangd_check_iar_comment_generated_database(tmp_path: Path) -> None:
    elf = _require_sample("iar_mock_with_comment.elf")
    arm_sys_inc = Path("/usr/arm-none-eabi/include")
    if not arm_sys_inc.exists():
        pytest.skip("arm-none-eabi-newlib headers not installed")

    proj_copy = tmp_path / "proj"
    shutil.copytree(SAMPLE_DIR / "src", proj_copy / "src")
    shutil.copytree(SAMPLE_DIR / "include", proj_copy / "include")

    report = inspect_elf(elf)
    generate_outputs(
        report,
        GenerateOptions(
            output_dir=proj_copy,
            root_dir=proj_copy,
            strip_prefix=str(SAMPLE_DIR),
            includes=[str(proj_copy / "include")],
            system_includes=[str(arm_sys_inc)],
        ),
    )

    res = subprocess.run(
        [
            "clangd",
            f"--compile-commands-dir={proj_copy}",
            f"--check={proj_copy / 'src' / 'main.c'}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    combined = res.stdout + "\n" + res.stderr
    assert res.returncode == 0, f"clangd --check failed:\n{combined}"
    assert "All checks completed, 0 errors" in combined, combined


def test_automatic_path_normalization_and_spaces_in_clangd(tmp_path: Path) -> None:
    elf = _require_sample("iar_mock_with_comment.elf")

    report = inspect_elf(elf)
    _, clangd_path, entries = generate_outputs(
        report,
        GenerateOptions(
            output_dir=tmp_path,
            includes=[r"C:\\mixed//slashes/\dir\\"],
            system_includes=[r"C:\Program Files (x86)\IAR Systems\inc//c\\"],
        ),
    )

    # Drive letters are lowercased, mixed/doubled slashes collapsed to single '/'
    assert "c:/work/sample/include" in entries[0]["arguments"]
    assert "-Ic:/mixed/slashes/dir" in entries[0]["arguments"]
    assert clangd_path is not None
    assert '"c:/Program Files (x86)/IAR Systems/inc/c"' in clangd_path.read_text(encoding="utf-8")

    # Verify clangd accepts a path with spaces in .clangd -isystem and messy strip_prefix slashes
    if shutil.which("clangd") is not None:
        spaced_dir = tmp_path / "sys headers (arm)"
        spaced_dir.mkdir()
        (spaced_dir / "stdint.h").write_text(
            "typedef unsigned int uint32_t;\ntypedef unsigned char uint8_t;\n",
            encoding="utf-8",
        )

        proj = tmp_path / "proj with spaces"
        shutil.copytree(SAMPLE_DIR / "src", proj / "src")
        shutil.copytree(SAMPLE_DIR / "include", proj / "include")
        messy_prefix = str(SAMPLE_DIR).replace("/", "//") + "//"
        generate_outputs(
            report,
            GenerateOptions(
                output_dir=proj,
                root_dir=proj,
                strip_prefix=messy_prefix,
                includes=[str(proj / "include")],
                system_includes=[str(spaced_dir)],
            ),
        )
        res = subprocess.run(
            ["clangd", f"--compile-commands-dir={proj}", f"--check={proj / 'src' / 'main.c'}"],
            capture_output=True,
            text=True,
            check=False,
        )
        combined = res.stdout + "\n" + res.stderr
        assert res.returncode == 0, combined
        assert "All checks completed, 0 errors" in combined, combined


def test_arm_and_iar_clangd_stubs_and_predef_macros(tmp_path: Path) -> None:
    elf = _require_sample("iar_mock_with_comment.elf")

    sys_inc = tmp_path / "iar_sys_inc"
    sys_inc.mkdir()
    (sys_inc / "stdint.h").write_text(
        "typedef unsigned int uint32_t;\ntypedef unsigned char uint8_t;\n",
        encoding="utf-8",
    )

    predef = tmp_path / "c_macros.h"
    predef.write_text("#define __ICCARM__ 1\n#define __VER__ 9050001\n", encoding="utf-8")

    proj = tmp_path / "iar_proj"
    shutil.copytree(SAMPLE_DIR / "src", proj / "src")
    shutil.copytree(SAMPLE_DIR / "include", proj / "include")

    # Overwrite main.c with real IAR language extensions & predefined macro checks
    (proj / "src" / "main.c").write_text(
        '#include <stdint.h>\n'
        '#include "config.h"\n'
        '#if !defined(__ICCARM__) || defined(__GNUC__)\n'
        '#error "Expected __ICCARM__ defined and __GNUC__ undefined via -undef + --predef-macros"\n'
        '#endif\n'
        '__no_init uint32_t retained_counter;\n'
        '__root const uint32_t fw_magic = 0x12345678UL;\n'
        '__packed struct pkt { uint8_t tag; uint32_t val; };\n'
        '__weak __ramfunc uint32_t ram_helper(void) {\n'
        '    void *sec = __section_begin("MY_SEC");\n'
        '    return (sec == 0) ? (uint32_t)BOARD_REV : 0U;\n'
        '}\n'
        'int main(void) { return (int)ram_helper(); }\n',
        encoding="utf-8",
    )

    report = inspect_elf(elf)
    _, clangd_path, _ = generate_outputs(
        report,
        GenerateOptions(
            output_dir=proj,
            root_dir=proj,
            strip_prefix=str(SAMPLE_DIR),
            includes=[str(proj / "include")],
            system_includes=[str(sys_inc)],
            predef_macros=predef,
        ),
    )

    assert clangd_path is not None
    clangd_text = clangd_path.read_text(encoding="utf-8")
    assert '"-funsigned-char"' in clangd_text
    assert '"-Wno-unaligned-access"' in clangd_text
    assert '"-ferror-limit=0"' in clangd_text
    assert '"-undef"' in clangd_text
    assert '"-D__no_init="' in clangd_text
    assert '"-D__ramfunc="' in clangd_text
    assert "Background: Build" in clangd_text
    assert "StandardLibrary: No" in clangd_text
    assert "Suppress: [drv_unknown_argument]" in clangd_text
    assert "InlayHints:" in clangd_text
    assert "ParameterNames: Yes" in clangd_text
    assert "Designators: Yes" in clangd_text
    assert r"PathMatch: [.*\.(c|h)$]" in clangd_text
    assert '"-xc"' in clangd_text

    if shutil.which("clangd") is not None:
        res = subprocess.run(
            ["clangd", f"--compile-commands-dir={proj}", f"--check={proj / 'src' / 'main.c'}"],
            capture_output=True,
            text=True,
            check=False,
        )
        combined = res.stdout + "\n" + res.stderr
        assert res.returncode == 0, f"clangd --check failed:\n{combined}"
        assert "All checks completed, 0 errors" in combined, combined


def test_iar_mfc_source_extraction_and_translation() -> None:
    cmd_sources_first = (
        r'"C:\work\sample\src\main.c" "C:\work\sample\src\hal\gpio.c" '
        r'-D BOARD_REV=2 -o "C:\work\sample\Debug\Obj\" --mfc --discard_unused_publics '
        r'--dependencies=ns "C:\work\sample\Debug\Obj\group.d" '
        r'--preprocess=c "C:\work\sample\Debug\List\group.i" '
        r'-f "C:\work\sample\opts.xcl" --endian little --cpu=Cortex-M4 --fpu=VFPv4_sp '
        r'--c99 --dlib_config "C:\iar\DLib_Config_Normal.h" '
        r'-I "C:\work\sample\include\" -Ohz -r'
    )
    assert _extract_iar_source_paths(cmd_sources_first) == [
        r"C:\work\sample\src\main.c",
        r"C:\work\sample\src\hal\gpio.c",
    ]

    translated = extract_flags_from_comment_command(cmd_sources_first, "iar")
    assert translated == [
        "-D",
        "BOARD_REV=2",
        "-mlittle-endian",
        "-mcpu=cortex-m4",
        "-mfpu=fpv4-sp-d16",
        "-mfloat-abi=hard",
        "-std=c99",
        "-I",
        r"C:\work\sample\include",
    ]

    # Flags before source files and compiler executable at the front
    cmd_flags_first = (
        r'"C:\iar\iccarm.exe" --mfc --discard_unused_publics -D FOO=1 '
        r'"C:\work\a.c" "C:\work\b.cpp" -I "C:\work\inc"'
    )
    assert _extract_iar_source_paths(cmd_flags_first) == [
        r"C:\work\a.c",
        r"C:\work\b.cpp",
    ]
    assert extract_flags_from_comment_command(cmd_flags_first, "iar") == [
        "-D",
        "FOO=1",
        "-I",
        r"C:\work\inc",
    ]

    commands, invocations = _parse_iar_comment_entries(
        [
            "IAR ELF Linker V9.50.2/W32 for ARM",
            "Input comments:",
            r"C:\work\sample\Debug\Obj\group.o:",
            "IAR ANSI C/C++ Compiler V9.50.2/W32 for ARM",
            cmd_sources_first,
        ]
    )
    assert r"c:/work/sample/src/main.c" in commands
    assert r"c:/work/sample/src/hal/gpio.c" in commands
    assert len(invocations) == 1
    assert len(invocations[0][0]) == 2


def test_iar_mfc_single_cu_elf_expands_all_sources_and_raw_mode(tmp_path: Path) -> None:
    if shutil.which("arm-none-eabi-gcc") is None or shutil.which("arm-none-eabi-objcopy") is None:
        pytest.skip("arm-none-eabi toolchain not installed")

    # Build a single-CU ARM ELF (simulating IAR --mfc collapsing multiple files into 1 DW_TAG_compile_unit)
    base_elf = tmp_path / "single_cu.elf"
    subprocess.run(
        [
            "arm-none-eabi-gcc",
            "-mcpu=cortex-m4",
            "-mthumb",
            "-std=c99",
            "-g",
            "-gno-record-gcc-switches",
            "-DBOARD_REV=2",
            "-DSYSTEM_CLOCK_HZ=72000000UL",
            f"-I{SAMPLE_DIR / 'include'}",
            "-c",
            str(SAMPLE_DIR / "src" / "main.c"),
            "-o",
            str(base_elf),
        ],
        check=True,
    )

    mfc_cmd = (
        rb'"C:\work\sample\src\main.c" "C:\work\sample\src\hal\gpio.c" '
        rb'-D BOARD_REV=2 -D SYSTEM_CLOCK_HZ=72000000UL '
        rb'-o "C:\work\sample\Debug\Obj\" --mfc --discard_unused_publics '
        rb'--dependencies=ns "C:\work\sample\Debug\Obj\group.d" '
        rb'--debug --endian=little --cpu=Cortex-M4 -e --fpu=None --c99 '
        rb'--dlib_config "C:\iar\DLib_Config_Normal.h" '
        rb'-I "C:\work\sample\include\" -Ohz'
    )
    comment_bin = tmp_path / "iar_mfc_comment.bin"
    rtmodel_bin = tmp_path / "iar_rtmodel.bin"
    comment_bin.write_bytes(
        b"\x00".join(
            [
                b"IAR ELF Linker V9.50.2/W32 for ARM",
                b"Input comments:",
                rb"C:\work\sample\Debug\Obj\group.o:",
                b"IAR ANSI C/C++ Compiler V9.50.2/W32 for ARM",
                mfc_cmd,
            ]
        )
        + b"\x00"
    )
    rtmodel_bin.write_bytes(b"__SystemLibrary\x00DLib\x00")

    mfc_elf = tmp_path / "iar_mfc.elf"
    subprocess.run(
        [
            "arm-none-eabi-objcopy",
            "--remove-section",
            ".comment",
            "--add-section",
            f".comment={comment_bin}",
            "--add-section",
            f".iar.rtmodel={rtmodel_bin}",
            str(base_elf),
            str(mfc_elf),
        ],
        check=True,
    )

    report = inspect_elf(mfc_elf)
    assert report.has_embedded_flags is True
    assert ".comment (IAR)" in report.flag_sources
    # Both main.c (from DWARF CU) and gpio.c (synthesized from MFC .comment) must be present
    assert len(report.user_compile_units) == 2
    cu_names = {Path(cu.full_source_path.replace("\\", "/")).name for cu in report.user_compile_units}
    assert cu_names == {"main.c", "gpio.c"}

    # Normal (clangd) mode strips --mfc, --discard_unused_publics, --dependencies=ns arg, and extra .c files
    out_clangd = tmp_path / "out_clangd"
    cc_path, clangd_path, entries = generate_outputs(
        report,
        GenerateOptions(output_dir=out_clangd, ignore_clang_headers=True),
    )
    assert cc_path.exists()
    assert clangd_path is not None and clangd_path.exists()
    clangd_text = clangd_path.read_text(encoding="utf-8")
    assert '"--mfc"' in clangd_text
    assert '"--discard_unused_publics"' in clangd_text
    assert len(entries) == 2
    for entry in entries:
        args = entry["arguments"]
        assert "--mfc" not in args
        assert "--discard_unused_publics" not in args
        assert not any("group.d" in a for a in args)
        assert not any("gpio.c" in a and entry["file"].endswith("main.c") for a in args)
        assert not any("main.c" in a and entry["file"].endswith("gpio.c") for a in args)
        assert "-mcpu=cortex-m4" in args
        assert "-std=c99" in args

    # --raw mode keeps raw IAR flags verbatim, defaults compiler to iccarm, and skips .clangd
    out_raw = tmp_path / "out_raw"
    rc = cli_main(["generate", str(mfc_elf), "--raw", "-o", str(out_raw)])
    assert rc == 0
    raw_cc = out_raw / "compile_commands.json"
    assert raw_cc.exists()
    assert not (out_raw / ".clangd").exists()
    raw_entries = json.loads(raw_cc.read_text(encoding="utf-8"))
    assert len(raw_entries) == 2
    for entry in raw_entries:
        args = entry["arguments"]
        assert args[0] == "iccarm"
        assert "--mfc" in args
        assert "--discard_unused_publics" in args
        assert "-Ohz" in args
        assert "--dlib_config" in args
        assert "--cpu=Cortex-M4" in args
        assert "--target=arm-none-eabi" not in args


def test_generate_raw_clang_producer(tmp_path: Path) -> None:
    elf = _require_sample("clang_with_flags.elf")
    out_raw = tmp_path / "clang_raw"
    rc = cli_main(["generate", str(elf), "--raw", "-o", str(out_raw)])
    assert rc == 0
    assert (out_raw / "compile_commands.json").exists()
    assert not (out_raw / ".clangd").exists()
    entries = json.loads((out_raw / "compile_commands.json").read_text(encoding="utf-8"))
    assert len(entries) == 2
    for entry in entries:
        args = entry["arguments"]
        assert args[0] == "clang"
        assert "-g" in args
        assert "-grecord-command-line" in args


def test_iar_duplicate_basename_does_not_mismatch(tmp_path: Path) -> None:
    commands, _ = _parse_iar_comment_entries(
        [
            "IAR ANSI C/C++ Compiler V9.50.2/W32 for ARM",
            r'"C:\work\drv_a\config.c" -D DRV=A',
            "IAR ANSI C/C++ Compiler V9.50.2/W32 for ARM",
            r'"C:\work\drv_b\config.c" -D DRV=B',
        ]
    )
    assert commands[r"c:/work/drv_a/config.c"] == r'"C:\work\drv_a\config.c" -D DRV=A'
    assert commands[r"c:/work/drv_b/config.c"] == r'"C:\work\drv_b\config.c" -D DRV=B'
