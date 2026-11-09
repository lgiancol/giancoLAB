#!/usr/bin/env python3
"""Create verified, local pre-migration backups; does not change storage layouts."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import tempfile


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def inspect(name):
    return json.loads(subprocess.check_output(['docker', 'inspect', name]))[0]


def main():
    os.umask(0o077)
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    destination = Path('/srv/backups/pre-migration') / timestamp
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    names = ['vaultwarden', 'rustdesk-hbbs', 'rustdesk-hbbr',
             'authentik-server-1', 'authentik-worker-1',
             'authentik-postgresql-1', 'ak-outpost-jellyfin-ldap']
    containers = {name: inspect(name) for name in names}
    helper_image = inspect('caddy_root')['Image']
    pg = containers['authentik-postgresql-1']
    pg_env = dict(entry.split('=', 1) for entry in pg['Config']['Env'] if '=' in entry)
    pg_user = pg_env.get('POSTGRES_USER', 'postgres')
    pg_db = pg_env.get('POSTGRES_DB', pg_user)
    # This file intentionally contains deployment secrets needed for recovery.
    (destination / 'container-inspect.SECRET.json').write_text(json.dumps(containers, indent=2))
    image_ids = sorted({c['Image'] for c in containers.values()})
    images = json.loads(subprocess.check_output(['docker', 'image', 'inspect', *image_ids]))
    (destination / 'images.json').write_text(json.dumps([
        {key: image.get(key) for key in ['Id', 'RepoTags', 'RepoDigests', 'Architecture', 'Os']}
        for image in images], indent=2))
    networks = sorted({network for c in containers.values()
                       for network in c['NetworkSettings'].get('Networks', {})})
    (destination / 'networks.json').write_bytes(
        subprocess.check_output(['docker', 'network', 'inspect', *networks]))

    def archive(source, name):
        output = destination / name
        with output.open('xb') as stream:
            run('docker', 'run', '--rm', '--network', 'none', '--read-only',
                '--mount', f'type=bind,source={source},target=/source,readonly',
                '--entrypoint', '/bin/tar', helper_image,
                '-czf', '-', '-C', '/source', '.', stdout=stream)
        # Read every member to catch truncation; verify SQLite files on private copies.
        sqlite_checked = 0
        with tarfile.open(output, 'r:gz') as tar:
            for member in tar:
                if not member.isfile():
                    continue
                data = tar.extractfile(member).read()
                if member.name.endswith(('.sqlite3', '.sqlite', '.db')):
                    if data.startswith(b'SQLite format 3\x00'):
                        with tempfile.TemporaryDirectory(prefix='backup-verify-') as tmp:
                            os.chmod(tmp, 0o700)
                            path = Path(tmp) / 'database.sqlite3'
                            path.write_bytes(data)
                            # Include sidecars from the same stopped-service snapshot.
                            for suffix in ['-wal', '-shm']:
                                try:
                                    sidecar = tar.extractfile(member.name + suffix)
                                except KeyError:
                                    continue
                                if sidecar is not None:
                                    Path(str(path) + suffix).write_bytes(sidecar.read())
                            with sqlite3.connect(path) as db:
                                results = db.execute('PRAGMA integrity_check').fetchall()
                                if results != [('ok',)]:
                                    raise RuntimeError(f'SQLite integrity failed: {name}/{member.name}')
                            sqlite_checked += 1
        print(f'Verified {name}; SQLite databases checked: {sqlite_checked}', flush=True)

    stopped = []
    try:
        for name in ['vaultwarden', 'rustdesk-hbbs', 'rustdesk-hbbr',
                     'authentik-server-1', 'authentik-worker-1']:
            if containers[name]['State']['Running']:
                # Include attempted stops in recovery even if interrupted.
                stopped.append(name)
                run('docker', 'stop', '--time', '30', name, stdout=subprocess.DEVNULL)
        for service, source in [('vaultwarden', '/srv/storage/vaultwarden'),
                                ('rustdesk', '/srv/storage/rustdesk'),
                                ('authentik', '/srv/appdata/authentik')]:
            archive(source, service + '-state.tar.gz')
            archive('/opt/stacks/' + service, service + '-deployment.tar.gz')
        with (destination / 'authentik-postgres.dump').open('xb') as stream:
            run('docker', 'exec', '-u', 'postgres', 'authentik-postgresql-1',
                'pg_dump', '-U', pg_user, '-d', pg_db, '--format=custom', stdout=stream)
        with (destination / 'postgres-globals.SECRET.sql').open('xb') as stream:
            run('docker', 'exec', '-u', 'postgres', 'authentik-postgresql-1',
                'pg_dumpall', '-U', pg_user, '--globals-only', stdout=stream)
        with (destination / 'authentik-postgres.dump').open('rb') as stream:
            run('docker', 'exec', '-i', 'authentik-postgresql-1',
                'pg_restore', '--list', stdin=stream, stdout=subprocess.DEVNULL)
    finally:
        # Always restart all services that were running; try every service on failure.
        failures = []
        for name in reversed(stopped):
            if subprocess.run(['docker', 'start', name], stdout=subprocess.DEVNULL).returncode:
                failures.append(name)
        if failures:
            raise RuntimeError('Could not restart: ' + ', '.join(failures))

    (destination / 'RESTORE.md').write_text('''# Pre-migration recovery set

CONFIDENTIAL: contains database contents, password hashes, API tokens, private
keys, and deployment secrets. Directory mode 0700; files mode 0600. This local
set is not encrypted and is not an off-server backup. Copy only via an encrypted
channel to protected storage; retain recovery credentials outside Vaultwarden.

## Verification performed

All gzip/tar members were read. SQLite integrity_check was run on private copies,
including archived WAL/SHM sidecars. PostgreSQL dump TOC was parsed successfully.
A successful application-level restore is a separate check.

## Restore outline (on an isolated replacement server)

1. Verify SHA256SUMS. Keep applications stopped during restore. Use the recorded
   image digests and PostgreSQL major version from images.json.
2. Restore each deployment archive into /opt/stacks/<service>, including .env.
   Restore state archives with original numeric ownership and modes into:
   /srv/storage/vaultwarden, /srv/storage/rustdesk, /srv/appdata/authentik.
   Each archive contains the CONTENTS of its directory, not its parent.
3. Recreate external networks using networks.json as a reference. Existing
   networks and subnet choices must not conflict with the replacement LAN.
4. For Authentik, start only PostgreSQL with fresh storage. Restore required
   roles from postgres-globals.SECRET.sql, reviewing existing-role conflicts.
   Restore authentik-postgres.dump with pg_restore into the intended empty
   database. Keep the original Authentik secret key and DB credentials from the
   deployment files. Start the Authentik server/worker after restoring data.
5. The LDAP outpost is dynamically managed by Authentik; container-inspect.SECRET.json
   records its configuration/token if needed. Reconcile its deployment via Authentik.
6. Start Vaultwarden and RustDesk after restoring all their state. Check vault
   login, representative vault items and attachments, RustDesk server public key
   and client connectivity, and Authentik login, MFA, LDAP and application flows.
7. Caddy, public/local DNS, host storage mounts/firewall and the Pi's VPN/DNS
   are external dependencies and are NOT included in this three-service set.

Never restore over the running production services merely to test this backup.
Never delete existing data/volumes until independent recovery has been tested.
''')
    hashes = []
    for path in sorted(destination.iterdir()):
        with path.open('rb') as stream:
            hashes.append(hashlib.file_digest(stream, 'sha256').hexdigest() + '  ' + path.name)
    (destination / 'SHA256SUMS').write_text('\n'.join(hashes) + '\n')
    # Marker is written only after archives/dumps and service restarts succeed.
    (destination / 'COMPLETE').write_text(timestamp + '\n')
    print('Backup completed:', destination, flush=True)


if __name__ == '__main__':
    main()
