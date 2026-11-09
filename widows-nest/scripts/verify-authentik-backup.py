#!/usr/bin/env python3
"""Restore a dump into an isolated temporary PostgreSQL container (RAM only)."""
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid


def main():
    backup = Path(sys.argv[1]).resolve()
    if not (backup / 'COMPLETE').is_file():
        raise RuntimeError('Refusing to verify an incomplete backup set')
    metadata = json.loads((backup / 'container-inspect.SECRET.json').read_text())
    image = metadata['authentik-postgresql-1']['Image']
    name = 'authentik-backup-check-' + uuid.uuid4().hex[:12]
    created = False
    try:
        subprocess.run(['docker', 'run', '-d', '--name', name, '--network', 'none',
                        '--tmpfs', '/var/lib/postgresql/data:rw,nosuid,nodev,size=512m',
                        '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
                        '-e', 'POSTGRES_DB=restorecheck', image],
                       check=True, stdout=subprocess.DEVNULL)
        created = True
        for attempt in range(90):
            ready = subprocess.run(['docker', 'exec', name, 'pg_isready',
                                    '-U', 'postgres', '-d', 'restorecheck'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError('Temporary PostgreSQL did not become ready')
        with (backup / 'authentik-postgres.dump').open('rb') as dump:
            subprocess.run(['docker', 'exec', '-i', name, 'pg_restore',
                            '-U', 'postgres', '-d', 'restorecheck', '--no-owner',
                            '--no-privileges', '--exit-on-error'], stdin=dump, check=True)
        result = subprocess.check_output(['docker', 'exec', name, 'psql',
                                          '-U', 'postgres', '-d', 'restorecheck',
                                          '-Atc', "SELECT count(*) FROM pg_tables WHERE schemaname='public'"],
                                         text=True).strip()
        message = ('Isolated PostgreSQL dump restore passed; public tables: ' + result +
                   '. Used the original PostgreSQL image, no network/host ports, '
                   'RAM-backed data. Ownership/ACL restoration and Authentik login '
                   'were not tested.\n')
        (backup / 'POSTGRES-RESTORE-VERIFIED.txt').write_text(message)
        print(message, end='', flush=True)
    finally:
        if created:
            subprocess.run(['docker', 'rm', '--force', name], check=True,
                           stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
