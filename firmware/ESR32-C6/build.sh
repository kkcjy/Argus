#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [[ ! -f main/lab_key.h ]]; then
    (umask 077; python3 -c 'import secrets; open("main/lab_key.h","x").write("#define LAB_KEY \""+secrets.token_hex(12)+"\"\n")')
fi
idf.py "${@:-build}"
