#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [[ -f build/CMakeCache.txt ]]; then
    cached=$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' build/CMakeCache.txt | head -n1)
    if [[ -n $cached && $cached != "$PWD" ]]; then
        echo "构建缓存指向旧路径 $cached，清理后重新编译。" >&2
        rm -rf build
    fi
fi
if [[ ! -f main/lab_key.h ]]; then
    (umask 077; python3 -c 'import secrets; open("main/lab_key.h","x").write("#define LAB_KEY \""+secrets.token_hex(12)+"\"\n")')
fi
idf.py "${@:-build}"
