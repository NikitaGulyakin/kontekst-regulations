#!/usr/bin/env python3
"""Create a local allowlist from four explicitly supplied original files."""
import argparse
import hashlib
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description='Подготовить список четырёх разрешённых регламентов')
    parser.add_argument('--output', required=True, help='Новый файл списка внутри защищённого контура')
    parser.add_argument('files', nargs=4, help='Ровно четыре оригинальных документа')
    args = parser.parse_args()
    hashes = []
    for name in args.files:
        path = Path(name)
        if path.suffix.lower() not in ('.txt', '.md', '.pdf', '.docx') or not path.is_file():
            parser.error('Каждый документ должен быть существующим файлом TXT, MD, PDF или DOCX.')
        digest = hashlib.sha256()
        with path.open('rb') as file:
            for block in iter(lambda: file.read(1024 * 1024), b''):
                digest.update(block)
        hashes.append(digest.hexdigest())
    if len(set(hashes)) != 4:
        parser.error('Все четыре файла должны отличаться по содержимому.')
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        parser.error('Файл списка уже существует. Укажите новое имя, чтобы не перезаписать его.')
    with os.fdopen(fd, 'w', encoding='utf-8') as file:
        json.dump({'sha256': hashes}, file, ensure_ascii=False, indent=2)
        file.write('\n')
    print('Создан список четырёх оригиналов:', output)


if __name__ == '__main__':
    main()
