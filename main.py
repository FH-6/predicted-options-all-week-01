"""Export the entry's binding receipt without network access or credentials."""

from pathlib import Path
import os
import shutil


def main():
    root = Path(os.getenv('MAKEFUN_BOT_DIR', Path(__file__).resolve().parent))
    output = Path(os.getenv('MAKEFUN_OUTPUT_DIR', '/output'))
    output.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(root / 'PREDICTED.json', output / 'PREDICTED.json')


if __name__ == '__main__':
    main()
