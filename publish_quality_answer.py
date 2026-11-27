"""Local editorial action by an authorized operator, with explicit human approval."""
import argparse
from pathlib import Path
import app
from quality_supplements import publish

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Добавить утверждённое разъяснение к пункту регламента.')
    for name in ('request','document','point','reviewer','text-file'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--database',type=Path)
    args=parser.parse_args()
    if args.database:
        app.DB_PATH=args.database
    app.init_db()
    with app.connect() as db:
        print(publish(db,args.request.removeprefix('Q-'),args.document,args.point,
                      Path(args.text_file).read_text(encoding='utf-8'),args.reviewer))
