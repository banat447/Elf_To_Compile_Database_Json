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
