# Extracting Compiler Predefined Macros

Compilers define built-in ("predefined") preprocessor macros automatically just by existing—for example `__ICCARM__`, `__GNUC__`, `__ARMCC_VERSION`, `__ghs__`, `__TI_COMPILER_VERSION__`, `__BYTE_ORDER__`, `__CHAR_UNSIGNED__`, and CPU/FPU feature macros.

When `clangd` parses embedded firmware headers, host Clang's built-in macros can send `#ifdef` branches down the wrong path (for example picking GCC intrinsics instead of IAR or Arm Compiler intrinsics). Passing the target compiler's predefined macros via `--predef-macros <file>` tells `e2cj` to add `-undef` and `-include <file>` to `.clangd`:

```bash
e2cj generate path/to/firmware.elf \
  --predef-macros c_macros.h \
  --system-include path/to/toolchain/include \
  -o path/to/project
```

> **Important:** Always pass the **exact same target, CPU, FPU, endianness, and language-standard flags** that your build uses when extracting predefined macros. Macros such as `__ARM_ARCH`, `__ARM_FP`, `__LITTLE_ENDIAN__`, and `__STDC_VERSION__` depend on those options.
>
> For C++ projects, switch the language flag (e.g. `-x c++`, `--c++`, or pass an `empty.cpp` file).

## Quick Reference

| Compiler | Command (C) |
| --- | --- |
| GCC / `arm-none-eabi-gcc` | `arm-none-eabi-gcc <flags> -dM -E -x c /dev/null > c_macros.h` |
| Clang | `clang <flags> -dM -E -x c /dev/null > c_macros.h` |
| Arm Compiler 6 (`armclang`) | `armclang <flags> -dM -E -x c /dev/null > c_macros.h` |
| Arm Compiler 5 (`armcc`) | `armcc <flags> --list_macros empty.c > c_macros.h` |
| IAR (`iccarm`, etc.) | `iccarm <flags> --predef_macros c_macros.h empty.c` |
| Green Hills (`ccarm`, `ccppc`, etc.) | See [Green Hills (GHS)](#green-hills-ghs-ccarm-ccppc) below |
| TI Arm Clang (`tiarmclang`) | `tiarmclang <flags> -dM -E -x c /dev/null > c_macros.h` |
| TI CGT (`armcl`) | `armcl <flags> --preproc_macros=c_macros.h empty.c` |

On Windows `cmd.exe`, replace `/dev/null` with `NUL` (or pass an empty `empty.c` file).

---

## GCC / `arm-none-eabi-gcc`

```bash
# Linux / macOS
arm-none-eabi-gcc -mcpu=cortex-m4 -mthumb -std=c99 -dM -E -x c /dev/null > c_macros.h

# Windows (cmd.exe)
arm-none-eabi-gcc -mcpu=cortex-m4 -mthumb -std=c99 -dM -E -x c NUL > c_macros.h
```

- `-dM -E` stops after preprocessing and emits every predefined macro as a `#define`.
- Add `-mfpu=... -mfloat-abi=...` if your build enables hardware floating point.
- For C++, use `-x c++` (and e.g. `-std=c++17`).

## Clang / LLVM

```bash
# Linux / macOS
clang --target=arm-none-eabi -mcpu=cortex-m4 -std=c99 -dM -E -x c /dev/null > c_macros.h

# Windows (cmd.exe)
clang --target=arm-none-eabi -mcpu=cortex-m4 -std=c99 -dM -E -x c NUL > c_macros.h
```

- Include `--target=...` so Clang emits target macros rather than host macros.
- For C++, use `-x c++`.

## Arm Compiler 6 (`armclang`)

`armclang` is Clang-based and uses the same `-dM -E` mechanism:

```bash
# Linux / macOS
armclang --target=arm-arm-none-eabi -mcpu=cortex-m4 -std=c99 -dM -E -x c /dev/null > c_macros.h

# Windows (cmd.exe)
armclang --target=arm-arm-none-eabi -mcpu=cortex-m4 -std=c99 -dM -E -x c NUL > c_macros.h
```

## Arm Compiler 5 (`armcc`)

Create an empty source file (`empty.c`) and invoke `--list_macros`:

```bash
armcc --cpu=Cortex-M4 --c99 --list_macros empty.c > c_macros.h
```

- Passing an empty file restricts output to compiler-predefined and command-line macros.
- Include your build's target options (`--cpu=...`, `--fpu=...`, `--apcs=...`, `-O...`, `--c99` / `--gnu`, etc.).

## IAR (`iccarm`, etc.)

Create an empty source file (`empty.c`) and invoke `--predef_macros`:

```bash
iccarm --cpu=Cortex-M4 --endian=little --fpu=None --c99 --predef_macros c_macros.h empty.c
```

- IAR writes standard `#define` directives directly to `c_macros.h`.
- Replace `iccarm` with the compiler driver for your target architecture (e.g. `iccavr`, `iccrh850`, `iccrl78`, `iccriscv`).
- For C++, pass `--c++` and an `empty.cpp` file.
- Include any `--dlib_config`, `--cpu=...`, `--fpu=...`, `--endian=...`, and language flags used by your build.

## Green Hills (GHS `ccarm`, `ccppc`, etc.)

Green Hills compilers do not universally expose a single `-dM -E` dump flag across all toolchain releases, so check your compiler version's manual first:

1. Try preprocessing an empty file with `-E` (and `-dM` if your version supports it):
   ```bash
   ccarm -cpu=cortexm4 -c99 -E -dM empty.c > c_macros.h
   ```
   (If `-dM` is rejected by your version, inspect your target `.tgt` / BSP headers under the GHS installation directory.)
2. If you use Vector PC-lint Plus tooling, `pclp_config` can interrogate `ccarm` / `ccppc` directly to extract built-in macros and include paths.
3. At minimum, common GHS identification macros to verify/define in a handwritten fallback header include `__ghs__` and `__GHS_VERSION_NUMBER__` (along with any architecture/endianness guards your codebase checks).

## Texas Instruments

### TI Arm Clang (`tiarmclang`)

`tiarmclang` is Clang-based and supports `-dM -E`:

```bash
# Linux / macOS
tiarmclang -mcpu=cortex-m4 -mthumb -std=c99 -dM -E -x c /dev/null > c_macros.h

# Windows (cmd.exe)
tiarmclang -mcpu=cortex-m4 -mthumb -std=c99 -dM -E -x c NUL > c_macros.h
```

### Legacy TI CGT (`armcl`)

Create an empty source file (`empty.c`) and use `--preproc_macros` (short form: `-ppm`):

```bash
armcl --preproc_macros=c_macros.h empty.c
```

- Pass your build's target flags (e.g. `-mv7M4`, `--float_support=...`, `--abi=eabi`, etc.).
- Built-in macros appear at the top of `c_macros.h` annotated with `/* Predefined */`.

---

## Cleanup Tips

Because `e2cj` passes `-undef` before `-include c_macros.h`, check the generated file if `clangd` reports warnings or errors on it:

- Remove any non-`#define` banner/log lines a toolchain prints to stdout.
- Check for macro redefinition warnings against `IAR_CLANGD_STUBS` or built-in Clang keywords (`__typeof__`, `__alignof__`, etc.) and comment out any conflicting lines if needed.
- Keep `c_macros.h` checked into your project or regenerated as part of your build setup when changing compiler versions or target flags.
