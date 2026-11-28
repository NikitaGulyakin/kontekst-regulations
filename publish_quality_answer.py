"""Local editorial action by an authorized operator, with explicit human approval."""
import argparse
from pathlib import Path
import app
import employee_mail
from quality_mail import MailConfig
from quality_supplements import for_request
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
    ticket = args.request.removeprefix('Q-')
    with app.connect() as db:
        status = employee_mail.send_chat_approval(db, ticket, for_request(db, ticket),
            lambda: MailConfig.from_environment('EMPLOYEE', recipient_required=False), employee_mail.allowed_employee)
        if status:
            print('Почтовая копия:', status)
