"""One-process local server and operator-only account creation."""
import argparse
import getpass
import os
from pathlib import Path

from .storage import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage',default=os.environ.get('POSTER_STORAGE',str(Path.home()/'.kometa-posters')))
    sub = parser.add_subparsers(dest='command',required=True)
    user = sub.add_parser('create-user')
    user.add_argument('name')
    user.add_argument('--role',required=True,choices=['contributor','maintainer'])
    serve = sub.add_parser('serve')
    serve.add_argument('--host',default='127.0.0.1')
    serve.add_argument('--port',default=8000,type=int)
    args = parser.parse_args()
    if args.command == 'create-user':
        password = getpass.getpass('Password (12+ characters): ')
        if password != getpass.getpass('Confirm password: '):
            parser.error('Passwords do not match')
        Store(args.storage).create_user(args.name,password,args.role)
        print('Account created.')
    else:
        from waitress import serve
        from .app import create_app
        app = create_app(args.storage)
        serve(app,host=args.host,port=args.port,threads=4,
              url_scheme='https' if app.config['SESSION_COOKIE_SECURE'] else 'http',
              max_request_body_size=8*1024**2+64*1024,channel_timeout=120,expose_tracebacks=False)


if __name__ == '__main__':
    main()
