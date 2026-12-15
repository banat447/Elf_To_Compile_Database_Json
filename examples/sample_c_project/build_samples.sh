#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

BUILD_DIR="$SCRIPT_DIR/build"
mkdir -p "$BUILD_DIR"

COMMON_FLAGS=(-std=c99 -DBOARD_REV=2 -DSYSTEM_CLOCK_HZ=72000000UL -Iinclude -Wall -Wextra)
SRCS=(src/main.c src/hal/gpio.c)

write_gt_compile_commands() {
    local out_json="$1"
    local compiler="$2"
    shift 2
    local extra_flags=("$@")

    python3 - "$SCRIPT_DIR" "$out_json" "$compiler" "${extra_flags[@]}" <<'PY'
import json
import os
import sys

root = sys.argv[1]
out_json = sys.argv[2]
compiler = sys.argv[3]
flags = sys.argv[4:]
srcs = ["src/main.c", "src/hal/gpio.c"]

entries = []
for src in srcs:
    abs_src = os.path.abspath(os.path.join(root, src))
    obj = os.path.join("build", os.path.basename(src) + ".o")
    entries.append({
        "directory": root,
        "file": abs_src,
        "arguments": [compiler, *flags, "-c", abs_src, "-o", obj],
    })

with open(out_json, "w", encoding="utf-8") as f:
    json.dump(entries, f, indent=2)
PY
}

echo "Building GCC samples..."
gcc -g -grecord-gcc-switches -frecord-gcc-switches "${COMMON_FLAGS[@]}" "${SRCS[@]}" -o "$BUILD_DIR/gcc_with_flags.elf"
write_gt_compile_commands "$BUILD_DIR/gcc_compile_commands.json" "gcc" -g -grecord-gcc-switches -frecord-gcc-switches "${COMMON_FLAGS[@]}"

gcc -g -gno-record-gcc-switches "${COMMON_FLAGS[@]}" "${SRCS[@]}" -o "$BUILD_DIR/gcc_no_flags.elf"
gcc -g3 -gno-record-gcc-switches "${COMMON_FLAGS[@]}" "${SRCS[@]}" -o "$BUILD_DIR/gcc_g3_macros.elf"

cp "$BUILD_DIR/gcc_with_flags.elf" "$BUILD_DIR/stripped.elf"
strip --strip-all "$BUILD_DIR/stripped.elf"

echo "Building Clang samples..."
clang -g -grecord-command-line "${COMMON_FLAGS[@]}" "${SRCS[@]}" -o "$BUILD_DIR/clang_with_flags.elf"
write_gt_compile_commands "$BUILD_DIR/clang_compile_commands.json" "clang" -g -grecord-command-line "${COMMON_FLAGS[@]}"

clang -g -gno-record-command-line "${COMMON_FLAGS[@]}" "${SRCS[@]}" -o "$BUILD_DIR/clang_no_flags.elf"

if command -v arm-none-eabi-gcc >/dev/null 2>&1; then
    echo "Building ARM bare-metal (arm-none-eabi-gcc) samples..."
    ARM_FLAGS=(-mcpu=cortex-m4 -mthumb "${COMMON_FLAGS[@]}")
    arm-none-eabi-gcc -g -grecord-gcc-switches -frecord-gcc-switches "${ARM_FLAGS[@]}" --specs=nosys.specs "${SRCS[@]}" -o "$BUILD_DIR/arm_gcc_with_flags.elf"
    write_gt_compile_commands "$BUILD_DIR/arm_gcc_compile_commands.json" "arm-none-eabi-gcc" -g -grecord-gcc-switches -frecord-gcc-switches "${ARM_FLAGS[@]}"

    arm-none-eabi-gcc -g -gno-record-gcc-switches "${ARM_FLAGS[@]}" --specs=nosys.specs "${SRCS[@]}" -o "$BUILD_DIR/arm_gcc_no_flags.elf"

    echo "Building synthetic IAR-format ARM ELF sample..."
    python3 - "$BUILD_DIR/iar_comment.bin" "$BUILD_DIR/iar_rtmodel.bin" <<'PY'
import sys
entries = [
    b"IAR ELF Linker V9.0.0/W32 for ARM",
    b"Input comments:",
    rb"C:\work\sample\Debug\Obj\main.o:",
    b"IAR ANSI C/C++ Compiler V9.0.0/W32 for ARM",
    rb'"C:\work\sample\src\main.c" -D BOARD_REV=2 -D SYSTEM_CLOCK_HZ=72000000UL -o "C:\work\sample\Debug\Obj\" --no_clustering --debug --endian=little --cpu=Cortex-M4 -e --fpu=None --dlib_config "C:\Program Files (x86)\IAR Systems\arm\inc\c\DLib_Config_Normal.h" -I "C:\work\sample\include\" -Oh --use_c++_inline',
    rb"C:\work\sample\Debug\Obj\gpio.o:",
    b"IAR ANSI C/C++ Compiler V9.0.0/W32 for ARM",
    rb'"C:\work\sample\src\hal\gpio.c" -D BOARD_REV=2 -D SYSTEM_CLOCK_HZ=72000000UL -o "C:\work\sample\Debug\Obj\" --no_clustering --debug --endian=little --cpu=Cortex-M4 -e --fpu=None --dlib_config "C:\Program Files (x86)\IAR Systems\arm\inc\c\DLib_Config_Normal.h" -I "C:\work\sample\include\" -Oh --use_c++_inline',
]
with open(sys.argv[1], "wb") as f:
    f.write(b"\x00".join(entries) + b"\x00")
with open(sys.argv[2], "wb") as f:
    f.write(b"__SystemLibrary\x00DLib\x00")
PY
    arm-none-eabi-objcopy \
        --remove-section .comment \
        --add-section .comment="$BUILD_DIR/iar_comment.bin" \
        --add-section .iar.rtmodel="$BUILD_DIR/iar_rtmodel.bin" \
        "$BUILD_DIR/arm_gcc_no_flags.elf" \
        "$BUILD_DIR/iar_mock_with_comment.elf"
    rm -f "$BUILD_DIR/iar_comment.bin" "$BUILD_DIR/iar_rtmodel.bin"
else
    echo "Skipping ARM samples (arm-none-eabi-gcc not found)."
fi

echo "Done! Built samples in $BUILD_DIR:"
ls -lh "$BUILD_DIR"
