<img src="assets/icon.svg" width="64" height="64" alt="e2cj logo">

# e2cj

Inspect ELF binaries for DWARF debug information and embedded compiler flags, and generate `clangd`-ready `compile_commands.json` and `.clangd` configuration files.

Built for legacy and embedded C builds (ARM GCC, Clang, IAR, GHS, ARMCC) on Windows and Linux where tools like `bear` or modern build-system compilation databases are unavailable.

## Features

- **ELF flag checker (`e2cj check`)**: Inspects `.debug_info` (`DW_AT_producer`), `.comment` (including IAR per-file command lines), `.GCC.command.line`, `.debug_macro` / `.debug_macinfo`, and `.debug_line` to report what flags, macros, and include directories are available.
- **Compilation database & `.clangd` generator (`e2cj generate`)**:
  - Reconstructs `compile_commands.json` from embedded flags or merges in a one-flag-per-line `--flags-file`, `--std`, `-D`, and `-I` overrides.
  - Infers project `-I` include paths from `.debug_line` when flags were not embedded.
  - Configures `.clangd` with `--target=<triple>`, mandatory ARM defaults (`-funsigned-char`, `-Wno-unaligned-access`, `-ferror-limit=0`), `-nostdinc` + `-isystem <dir>` for target system headers, IAR keyword/intrinsic stubs, C-header `PathMatch` rules, and compiler-specific `CompileFlags.Remove` rules.
  - Supports `--raw` to emit the raw extracted compiler commands to `compile_commands.json` without clangd translation, filtering, or `.clangd` generation.
  - Supports IAR Multi-File Compilation (`--mfc`) `.comment` entries by associating every source file in the invocation with its flags and stripping `--mfc` / `--discard_unused_publics` in clangd mode.
  - Supports `--predef-macros <file>` (e.g. from `iccarm --predef_macros c_macros.h` or `arm-none-eabi-gcc -dM -E`) to pass `-undef` + `-include <file>` so headers take the target compiler's `#ifdef` branch.
  - Automatically normalizes mixed/doubled Windows and POSIX path slashes and lowercases Windows drive letters (`c:/...`) for `clangd` compatibility.
- **Pure Python**: Only depends on `pyelftools`, so it runs on Windows and Linux with zero native build dependencies.

## Installation

```bash
pip install -e .
```

Or run directly without installing:

```bash
PYTHONPATH=src python3 -m e2cj.cli --help
```

## Quick Start

### 1. Check whether an ELF file contains embedded compilation flags

```bash
e2cj check path/to/firmware.elf -v
```

### 2. Generate `compile_commands.json` and `.clangd` directly (when flags are embedded)

```bash
e2cj generate path/to/firmware.elf -o path/to/project
```

### 3. Generate with a fallback flags file, C standard, defines, and target system headers

```bash
e2cj generate path/to/firmware.elf \
  --flags-file flags.txt \
  --root c:/work/my_project \
  --std c99 \
  -DDEBUG=1 \
  --system-include c:/toolchains/arm/include \
  -o c:/work/my_project
```

Passing `--system-include <dir>` (or `--ignore-clang-headers`) adds `-nostdinc` and `-isystem <dir>` to `.clangd` so `clangd` resolves standard headers from your target toolchain instead of host Clang headers.

### 4. Output raw extracted compiler commands

```bash
e2cj generate path/to/firmware.elf --raw -o path/to/project
```

This writes `compile_commands.json` with the raw flags/commands extracted from the ELF (no vendor-flag translation, filtering, target injection, or `.clangd` generation). Some flags—such as optimization flags—may still be absent if the compiler did not record them.

## Compiler Flags to Embed Build Commands in ELFs

To let `e2cj` recover compilation flags directly from an ELF without a separate `--flags-file`, compile with the appropriate debug/recording flags for your toolchain:

| Compiler | Flags to Add | Notes |
| --- | --- | --- |
| **IAR** (`iccarm`, etc.) | `--debug` (or `-r`) | IAR automatically records per-object command lines in the ELF `.comment` section (under `Input comments:`) via `ilink`. `--mfc` (multi-file compilation) is supported. |
| **GCC / `arm-none-eabi-gcc`** | `-g -grecord-gcc-switches -frecord-gcc-switches` | Records flags in `DW_AT_producer` / `.GCC.command.line`. Add `-g3` to also embed macro definitions in `.debug_macro` / `.debug_macinfo`. |
| **Clang / `armclang` / `tiarmclang`** | `-g -grecord-command-line` | Records flags in `DW_AT_producer`. Add `-fdebug-macro` / `-g3` for macro info where supported. Some driver/optimization flags may be omitted depending on compiler version. |
| **Arm Compiler 5 (`armcc`)** | `-g` (or `--debug`) | Emits DWARF debug info and producer metadata, but does **not** record the full command line. Pass `--flags-file` for missing `-D`, `-I`, and target flags. |
| **Green Hills (`ccarm`, `ccppc`, etc.)** | `-G` (e.g. `-G -dwarf4` or `-dual_debug`) | Generally does **not** embed full CLI flags in `DW_AT_producer` or `.comment`. Pass `--flags-file` (you can inspect commands with `gbuild -v`). |
| **Legacy TI CGT (`armcl`)** | `-g` | Emits DWARF debug info without full CLI flags. Pass `--flags-file` for `-D`, `-I`, and target options. |

> **Tip:** To extract compiler predefined/built-in macros (such as `__ICCARM__`, `__GNUC__`, `__ARMCC_VERSION`, `__ghs__`, or `__TI_COMPILER_VERSION__`) for `--predef-macros`, see [docs/predefined_macros.md](docs/predefined_macros.md).

## Development & Tests

Build the synthetic GCC, Clang, ARM (`arm-none-eabi-gcc`), and IAR-format ELF test fixtures and run the test suite:

```bash
bash examples/sample_c_project/build_samples.sh
pytest -v
```

## Disclaimer

This software is provided "as is", without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose, and noninfringement. Use at your own risk.

## License

Licensed under the [MIT License](LICENSE). See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for third-party dependency licenses.
