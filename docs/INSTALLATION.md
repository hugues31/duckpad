# Installation and accounts

## Join your team

If your team already runs Duckpad, open its address in your browser and ask an
administrator for an account and project access. You do not need to install
Python, Git or Duckpad on your own computer to use that server.

## Run with Docker

Docker supplies Python, Git and Duckpad. Use Docker Engine on Linux or Docker
Desktop running **Linux containers** on macOS or Windows. The image supports
native `linux/amd64` (AVX2 and BMI2) and `linux/arm64`. Pipeline execution
requires Landlock ABI 2+ in the container's Linux kernel. On Docker Desktop this
is the VM or WSL2 kernel. If a run reports that Landlock is unavailable, update
or switch the Linux engine. To check the ABI from inside a running container,
run `docker exec duckpad python -c "import ctypes; print(ctypes.CDLL(None).syscall(444, 0, 0, 1))"`;
the result must be at least 2. The container always uses isolated execution. For a
trusted single-user workstation you can explicitly select the Python package's
[trusted local mode](#trusted-local-mode).

```sh
docker run -d --name duckpad --init --restart unless-stopped -p 127.0.0.1:8765:8765 -v duckpad-data:/data ghcr.io/hugues31/duckpad:0.32
```

Docker pulls the image, binds port 8765 to your computer's loopback interface
and creates the named volume. The `0.32` tag follows the compatible releases of
the current line; from 1.0, use the major version, such as `1`. `--init` runs a
minimal init process that forwards stop signals and reaps the SQL worker
processes, and `--restart unless-stopped` starts Duckpad again after a crash or
a reboot, unless you stopped it. Run `docker logs duckpad` privately, open the
one-time setup link and choose a password for **admin**. On subsequent visits,
sign in at `http://127.0.0.1:8765`. If you map a different host port, use it in
the link too. Treat the setup link and generated password in the logs as secrets.

Choose **Open example project → Run** in `dev`. Open **Regional revenue**, select
its **report** output in **Data**, and click South’s **net_share** cell to see
the source orders. Then try [uploading your own CSV](YOUR_DATA.md) in an empty
project. The [Northstar tour](EXAMPLE.md) explains the example results.

`docker ps` shows **healthy** once the web interface responds. To check the SQL
worker too, run the example. Use `docker stop duckpad` and `docker start duckpad`
to stop and restart. Accounts, projects, keys and history live in
`duckpad-data:/data`. Docker initializes a new named volume with the image's
ownership. A bind mount must be writable by UID/GID **10001:10001**.

### Docker Compose

Save the [Compose example](../compose.yaml) as `compose.yaml` and run
`docker compose up -d`. Read the setup link with `docker compose logs duckpad`.
The example uses the same image tag, options, port and named volume as the
command above. Stop the first container before switching. Use `docker compose
stop` and `docker compose start` for normal restarts. Set `DUCKPAD_VERSION` in a
local `.env` file to choose another line or pin a published version (the package
version without the leading `v`).

### Coolify

[Coolify](https://coolify.io) runs the published image behind its proxy, which
provides the domain and HTTPS certificate. Python and Git come with the image.
Coolify cannot build the repository's `Dockerfile`: it serves development
previews and needs a locally prepared base image. In a Coolify project, add a
**Docker Compose** resource, the one without a Git repository, and paste:

```yaml
services:
  duckpad:
    image: ghcr.io/hugues31/duckpad:0.32
    init: true
    restart: unless-stopped
    environment:
      - SERVICE_URL_DUCKPAD_8765
      - DUCKPAD_MASTER_KEY=${SERVICE_REALBASE64_32_MASTERKEY}
      - FORWARDED_ALLOW_IPS=${FORWARDED_ALLOW_IPS:-10.0.0.0/8}
    volumes:
      - duckpad-data:/data
```

- `SERVICE_URL_DUCKPAD_8765` asks Coolify for a domain routed to port 8765, so no
  port is published on the server. To use your own domain, edit it in the
  service's settings before deploying and keep the port, as in
  `https://duckpad.example.com:8765`. Coolify serves it without the port and, for
  `https://`, obtains its certificate.
- `DUCKPAD_MASTER_KEY` receives a key that Coolify generates once and keeps in the
  service's **Environment Variables**, outside the data volume. Copy the value of
  `SERVICE_REALBASE64_32_MASTERKEY` and keep it with your backups: without it, the
  [stored secrets](#secrets-and-the-master-key) cannot be decrypted.
- `FORWARDED_ALLOW_IPS` trusts Coolify's proxy, which reaches Duckpad through a
  Docker network. Coolify's installation script creates these networks in
  `10.0.0.0/8`; if your server uses another address pool, set the variable to it.
  Duckpad then applies the [sign-in limit](#reverse-proxy) to each user's own
  address and detects HTTPS: the session cookie is only sent over HTTPS, and
  [OAuth apps](MCP.md#web-apps-and-oauth) can connect. Plain `http://` domains
  work too.

Deploy, then open the service's **Logs**. The first-launch link starts with
`http://127.0.0.1:8765`: replace that part with your domain, as in
`https://duckpad.example.com/#setup=…`, or sign in as `admin` with the generated
password printed below it. The server must meet the [Docker requirements](#run-with-docker):
AVX2 and BMI2 on amd64, and Landlock ABI 2+ in its kernel.

**Pull latest and restart** moves the service to the newest compatible release
of its line. To change line or pin a version, replace `0.32` in **Edit Compose
file**, after reading the release notes. To
[back up](#back-up-upgrade-and-recover-a-container), stop the service and run the
commands on the server with the volume name shown in **Persistent Storage**.

Coolify's default proxy, Traefik, stops reading a request after 60 seconds, which
cuts [uploads](YOUR_DATA.md) that take longer. To allow them, add these lines to
the `command` list in **Servers → your server → Proxy**, then restart the proxy:

```yaml
- '--entrypoints.http.transport.respondingTimeouts.readTimeout=30m'
- '--entrypoints.https.transport.respondingTimeouts.readTimeout=30m'
```

### Back up, upgrade and recover a container

1. Record the running version with `docker exec duckpad duckpad --version` and
   read the target release notes. Stop the server and use the **current image**
   for the backup. Replace `OLD_VERSION` with the recorded package version.
   Pick a new archive name for each backup.

   ```sh
   docker stop duckpad
   docker run --rm -v duckpad-data:/data ghcr.io/hugues31/duckpad:OLD_VERSION duckpad backup /data/before-upgrade.tar.gz --home /data/duckpad
   docker cp duckpad:/data/before-upgrade.tar.gz ./before-upgrade.tar.gz
   ```

   Keep the unencrypted archive private, together with any separately supplied
   master key. For Compose, use `docker compose stop duckpad` and
   `docker compose cp duckpad:/data/before-upgrade.tar.gz ./before-upgrade.tar.gz`.

2. After backup succeeds, pull the line tag again, remove the stopped container,
   and start the image on the **same volume**. To move to a newer line, replace
   `0.32` after reading its release notes.

   ```sh
   docker pull ghcr.io/hugues31/duckpad:0.32
   docker rm duckpad
   docker run -d --name duckpad --init --restart unless-stopped -p 127.0.0.1:8765:8765 -v duckpad-data:/data ghcr.io/hugues31/duckpad:0.32
   ```

   At startup, Duckpad keeps a copy of the instance database, then upgrades it in
   place. With Compose, run `docker compose pull`, then `docker compose up -d`;
   set `DUCKPAD_VERSION` first to change line. Sign in with the existing account
   and open your project. Rerun it to populate the in-memory results.

3. To roll back, stop the new server: an older Duckpad refuses a database that a
   newer one upgraded. Restore with the **old version** into a fresh volume,
   retaining the original path inside the container:

   ```sh
   docker run --rm -v duckpad-restored:/data -v duckpad-data:/backup:ro ghcr.io/hugues31/duckpad:OLD_VERSION duckpad restore /backup/before-upgrade.tar.gz --home /data/duckpad
   ```

   Start the old image with `duckpad-restored:/data`. To restore from the
   external copy instead, mount its directory read-only at `/backup` and grant
   UID 10001 read access to the archive. See [backup contents](#upgrades-and-backups).

For a lost password, run `docker exec -it duckpad duckpad reset-password --home /data/duckpad`
(or `docker compose exec duckpad duckpad reset-password --home /data/duckpad`).
Sign in with the replacement password and change it in **User settings**.

<a id="start"></a>

## Install with Python

You need **Python 3.11 or later** and **Git**. If you are not on Linux, read the
[platform requirements](#platform-requirements) first.

1. Open a terminal. Create and activate a virtual environment, so that Duckpad
   stays separate from the Python packages of your operating system. On Linux
   and macOS:

   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   ```

   In Windows PowerShell, run `python -m venv .venv`, then `.venv\Scripts\Activate.ps1`.

2. Install and start Duckpad:

   ```sh
   pip install duckpad
   duckpad start
   ```

3. Your browser opens Duckpad. On the first launch, choose the password of the
   administrator account, `admin`. You are signed in, and this is the password
   you will use from now on.

   ![The first-launch page asks for the admin password twice, then signs in](images/first-launch-setup.png)

Keep the terminal open while you use Duckpad, and press **Ctrl+C**
there to stop it. Next time, activate the same virtual environment from the same
folder and run `duckpad start` again.

If no browser opens, for example over SSH, open the setup link printed in the
terminal. You can also sign in as `admin` with the generated password printed
below it. The link works once and stops working when Duckpad restarts; the
generated password stays valid until you choose your own. Lost your password?
[Reset it from the terminal](#reset-a-lost-password).

### Platform requirements

Python and Git must be on `PATH`. The default isolated SQL mode also requires **Linux with Landlock ABI 2 or later** (Linux 5.19+ with Landlock enabled); unsupported hosts refuse execution rather than automatically running without isolation. For a trusted macOS or Windows workstation, explicitly select [trusted local mode](#trusted-local-mode). Release wheels include the frontend, Monaco and its workers; Node.js is not needed to run the installed application.

The distribution is available on [PyPI](https://pypi.org/project/duckpad/).
Version tags also create a GitHub release with downloadable wheels. To install
a downloaded wheel, use `pip install <wheel-file>`.

### Instance directory and options

The default instance directory depends on the operating system: `$XDG_DATA_HOME/duckpad`, or `~/.local/share/duckpad`, on Linux and other Unix systems; `~/Library/Application Support/Duckpad` on macOS; `%LOCALAPPDATA%\Duckpad` on Windows. `duckpad start --help` shows it. Authentication, connection settings and execution history are kept there, outside project repositories.

```sh
duckpad start --home /path/to/my-instance --port 8765 --no-browser
```

Only one backend may own an instance directory at a time. Use separate `--home` directories for independent instances. The default address is `127.0.0.1`.

For air-gapped deployments, [download extensions on any connected computer and
import them into Duckpad](OFFLINE_EXTENSIONS.md) before running connectors that
need them.

### Version and instance diagnostics

```sh
duckpad --version
duckpad info
duckpad info --home /path/to/my-instance --json
```

`info` reports the Duckpad, Python and installed DuckDB versions, platform,
instance/database paths and master-key source without opening the instance or
printing secrets. Use the same `--home` and environment as the server.
Administrative commands exit with 0 on success, 1 for operational failures and
2 for invalid arguments. `duckpad run`, `duckpad validate` and `duckpad mcp` use
the [client exit codes](AUTOMATION.md#exit-codes) instead.

### Run in the background

On Linux, initialize your instance interactively and stop it, then generate a
systemd user unit with the current Python executable and instance path:

```sh
mkdir -p ~/.config/systemd/user
duckpad service-unit > ~/.config/systemd/user/duckpad.service
systemctl --user daemon-reload
systemctl --user enable --now duckpad
systemctl --user status duckpad
journalctl --user -u duckpad -f
systemctl --user stop duckpad
systemctl --user start duckpad
```

`service-unit` only prints configuration. It accepts the same `--home`, `--host`,
`--port`, `--log-level` and `--trusted-local` options as `start`. Add an
owner-readable `EnvironmentFile=` for deployment settings; the service does not
inherit your shell's environment. Regenerate the unit if you move the Python
installation. To continue after logout, configure
[lingering](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html).
On other platforms use their service manager; containers manage `duckpad start
--no-browser` directly. Duckpad does not install its own daemon.

### Reset a lost password

An instance administrator resets other people's passwords in **Instance settings →
Users and permissions**. If you lost the administrator password, run this command
on the computer or container where Duckpad runs. It works while Duckpad is running:

```sh
duckpad reset-password
```

It prints a new generated password for `admin` and signs out that account's
sessions. Sign in with it, then choose your own in **User settings → Password →
Change password**. To reset another local account, name it, and pass the `--home` used
with `duckpad start` if you chose one:

```sh
duckpad reset-password analyst --home /path/to/my-instance
```

In a container built from the repository's `Dockerfile`, run
`docker exec -it <container> duckpad reset-password --home /data/duckpad`.
Single sign-on and service accounts have no Duckpad password, and a deactivated
account must be reactivated first. The command needs access to the instance
directory, which already holds the instance's secrets: run it as the
operating-system user that runs Duckpad, with the same `DUCKPAD_MASTER_KEY_FILE`
or `DUCKPAD_MASTER_KEY` if you [provide the master key](#secrets-and-the-master-key).

After a failed attempt, the sign-in page shows these steps too:

![After a failed sign-in, the sign-in page explains how to reset a forgotten password](images/sign-in-recovery.png)

## Upgrades and backups

Stop Duckpad, then create a private archive:

```sh
duckpad backup
duckpad backup ~/backups/ --home /path/to/my-instance
duckpad backup /path/to/backups/before-upgrade.tar.gz --home /path/to/my-instance
```

Without a destination, Duckpad creates a timestamped archive in the current
directory. A directory destination also gets an automatic name; missing parent
folders are created. Existing archives are never overwritten, and the command
prints the final size. Rebuildable Python caches are excluded by default; use
`--include-python-cache` to include them. Offline DuckDB extensions are always kept.

The archive includes the database, projects, Git history, uploads, the copies of
[published datasets](CATALOG.md#publish-an-output) and the local master key. It
is unencrypted and owner-readable on POSIX. Keep external keys, secret sources
and external data separately. Symbolic links are preserved, not followed. Avoid
external edits and other maintenance during backup.

To restore a trusted archive, stop Duckpad and move any existing instance aside
(or empty its directory, for example a mounted volume):

```sh
duckpad restore /path/to/backups/before-upgrade.tar.gz
```

`restore` checks the original absolute path, validates the archive and database,
then moves the extracted instance into place. It accepts a backup of this release
or of an earlier one, whose database the next start upgrades, and refuses a backup
of a newer release. It refuses a nonempty destination; optional `--home` must
match the original path. Restore with the original operating-system user and
provide external keys before restarting. Moving an instance to another path is not supported. A project ZIP
is not an instance backup.

### Back up a service or container

With the systemd unit above:

```sh
systemctl --user stop duckpad &&
  duckpad backup ~/backups/ &&
  systemctl --user start duckpad
```

For the [Compose service below](#secrets-from-docker-or-kubernetes), use its same
image and persistent `/data` volume, with a writable backup mount. The image
runs as UID/GID 10001:

```sh
mkdir -p backups
sudo chown 10001:10001 backups
chmod 700 backups
docker compose stop duckpad &&
  docker compose run --rm --no-deps -v "$PWD/backups:/backups" duckpad duckpad backup /backups --home /data/duckpad &&
  docker compose start duckpad
```

These sequences leave the service stopped if the backup fails; fix the reported
error before starting it again. `docker exec` cannot make an offline backup of
the running server. For restoration, use the same one-off container and mounts
with `duckpad restore /backups/<archive>.tar.gz` after moving the old instance aside.
See [Compose run](https://docs.docker.com/reference/cli/docker/compose/run/).

### Upgrade

Read the [release notes](https://github.com/hugues31/duckpad/releases), stop
Duckpad and [back it up](#upgrades-and-backups), then run
`pip install --upgrade duckpad` and start it again. To stay on a release line,
name it in the requirement: `pip install --upgrade "duckpad==0.32.*"`, or
`"duckpad>=1,<2"` from 1.0. The [compatibility policy](COMPATIBILITY.md) lists
the supported upgrades. The first start upgrades the instance database. Before
changing it, Duckpad copies it to the `upgrade-copies` folder of the instance
directory, as `<time>-<revision>.sqlite`, keeps the three most recent copies and
prints the new copy's path.

To return to the previous release, stop Duckpad, reinstall that release and
restore the backup taken before the upgrade. Without that backup, put the newest
copy in place of `instance.sqlite` and delete `instance.sqlite-wal` and
`instance.sqlite-shm` if they exist: the copy holds the database only, not the
project files.

Startup refuses a database that a newer release upgraded, without changing it:
install that release, or restore a backup taken before the upgrade. Instances of
0.x releases before 0.29.0 cannot be upgraded; keep their backup and choose a new
instance directory:

```sh
duckpad start --home /path/to/new-instance
```

Set up the administrator account and connections, then import project ZIPs that
follow the current [file format](AUTHORING.md). Execution history stays in the
original instance backup.

## Instance monitoring

Instance administrators can open **Instance settings → Monitoring** to inspect
the available space on the filesystem holding the instance directory, system
memory visible to the backend, backend resident memory, uptime and version.
The disk figure includes other applications on that filesystem; it does not
measure remote connections, separate project mounts or directory sizes. System
memory can reflect the host rather than a container's quota. Backend memory
excludes SQL worker processes. Unavailable counters are reported independently.
A warning appears when at most 10% of the data disk remains available.

Instance admins can monitor server CPU and RAM in the top bar. Click either
indicator for two minutes of history. Values are machine-wide and include other
applications; in a container they usually reflect the host rather than the
container's limits.

The same page shows recent Duckpad and Uvicorn logs, newest first, with minimum
severity and case-insensitive text filters. While the page is open, it refreshes
every 5 seconds by default; choose another interval or Manual next to the
Refresh button. Capture follows the server's configured log level. Successful
monitoring requests do not enter this history.

Duckpad keeps up to 1,000 entries in backend memory, truncates each
message to 4,000 characters, and returns up to 200 matches. Restarting clears
the history. It does not read arbitrary server files or capture stdout, the
initial admin password, reverse-proxy logs or historical container logs. Common
credential fields, authorization headers and URL credentials are masked before
retention, and access-log query strings and client addresses are omitted.
Application messages and exception traces may still contain sensitive data;
only instance administrators can access either monitoring endpoint. Use the
deployment's existing log collection for durable history and alerting.

Successful GET requests used for background polling (workspace, resources, worktree
snapshots, status, and generations) are logged at DEBUG. The default INFO level
still shows other requests, including failed polling requests. Use
`duckpad start --log-level debug` to include polling in the server logs.

Debug also logs complete tracebacks of assistant provider failures; see
[assistant troubleshooting](ASSISTANT.md#troubleshoot-provider-failures).

## Reverse proxy

Behind an HTTPS reverse proxy, set `DUCKPAD_SECURE_COOKIES=1` so the session cookie is only sent over HTTPS.
The variable accepts `1`, `true`, `yes` or `on`, and `0`, `false`, `no`, `off` or an empty value;
`duckpad start` refuses any other value instead of leaving cookies unprotected.

Password attempts are limited per client: 12 per minute for each IPv4 address or
IPv6 /64 network. This covers sign-in, the first-launch setup link and the current
password asked before a password change; successful attempts do not count. Each
account also slows down after 5 failed attempts in a row, from any client: every
further failure doubles the wait before the next attempt, up to one minute, until
a successful attempt or an hour without one. A browser where the account already
signed in skips that wait at sign-in, so failures sent by others cannot lock its
owner out; the current-password check keeps it. Duckpad reads the
client address from the proxy's `X-Forwarded-For` header only when the request comes
from an address listed in `FORWARDED_ALLOW_IPS` (by default, `127.0.0.1`). When the
proxy runs on another host or container, set `FORWARDED_ALLOW_IPS` to the proxy's
address, or a comma-separated list of addresses or networks:

```sh
FORWARDED_ALLOW_IPS=172.18.0.2 duckpad start --host 0.0.0.0 --no-browser
```

Without it, every user appears to come from the proxy and shares one limit, so 12
failed sign-ins within a minute block everyone's sign-in. List only proxies: a client
that can reach Duckpad directly from a trusted address can choose its reported address.
Duckpad prints a reminder at startup when it listens on a non-loopback address and
`FORWARDED_ALLOW_IPS` is not set.

Apps that connect through OAuth, such as the claude.ai and ChatGPT connectors
([external agents](MCP.md#web-apps-and-oauth)), need Duckpad to know its public
address: keep the original `Host` header in the proxy, and let Duckpad see that
clients use HTTPS, either through `X-Forwarded-Proto` from a proxy listed in
`FORWARDED_ALLOW_IPS` or with `DUCKPAD_SECURE_COOKIES=1`.

File uploads are limited to 1 GiB per file. Allow request bodies of that size in the
proxy, for example with `client_max_body_size` in nginx. For larger files, an
instance admin can grant a local connection whose root contains them.

Duckpad bounds every other request body itself, before reading it: 64 KiB for the
requests that need no sign-in, such as sign-in and setup, 64 MiB for project
saves, and 8 MiB for other API requests. ZIP imports and extension binaries keep
their own limits. Larger requests receive `413`.

## Secrets and the master key

Duckpad encrypts the secrets it stores in `instance.sqlite` with AES-256-GCM:
secret connection parameters, the SSO client secret, assistant provider API keys
and account SSH private keys. A copy of the database alone reveals none of them,
and each value only decrypts in its own field. Passwords, sessions and API tokens
are stored as hashes.

The master key comes from the first of:

- `DUCKPAD_MASTER_KEY_FILE`, the path of a file holding the key, such as a Docker
  or Kubernetes secret;
- `DUCKPAD_MASTER_KEY`, the key itself. Duckpad reads it at startup and removes it
  from its environment, so Git and SQL workers never inherit it;
- `duckpad-master.key` in the instance directory, created with mode 0600 on the
  first start.

Generate a key with `openssl rand -base64 32`. With the default key file, a copy or
backup of the whole instance directory also contains the key. Keep it private, or
provide the key from outside the directory: Duckpad prints a reminder at startup
when it listens on a non-loopback address with the key in the instance directory.
Back the key up separately from the instance. Without it, the secrets are lost:
startup refuses an instance whose secrets were encrypted with a key that is not
provided, names that key's identifier, and never replaces a missing key file.

To rotate the key, put the new key on the first line of the key file and keep the
previous one on a later line, then restart. The first key encrypts; the others
only decrypt. At startup, Duckpad encrypts every secret again with the first key,
then rewrites the database file so that no deleted page keeps a previous value.
Remove the previous key after that restart. `DUCKPAD_MASTER_KEY` accepts several
keys separated by commas.

Encryption protects copies of the database, not a running server: anyone who
controls the Duckpad process or can read the key can decrypt the secrets. An
instance administrator can also change a connection's host while keeping its
saved password, and so send that password to a server they control.

### Secrets from Docker or Kubernetes

Connections can also [read their secrets from the server](CONNECTORS.md#secrets-from-the-server),
from `DUCKPAD_SECRET_*` environment variables or files in `DUCKPAD_SECRETS_DIR`
(`/run/secrets` by default), instead of storing them. With Docker Compose and the
published image, which runs as UID 10001 with its home in `/data`:

```yaml
services:
  duckpad:
    image: ghcr.io/hugues31/duckpad:0.32
    init: true
    restart: unless-stopped
    ports: ["127.0.0.1:8765:8765"]
    volumes: ["duckpad-data:/data"]
    environment:
      DUCKPAD_MASTER_KEY_FILE: /run/secrets/duckpad_master_key
      DUCKPAD_SECRET_PG_DEV_PASSWORD: ${PG_DEV_PASSWORD}
    secrets: [duckpad_master_key, pg_prod_password]
secrets:
  duckpad_master_key:
    file: ./secrets/duckpad-master.key
  pg_prod_password:
    file: ./secrets/pg_prod_password
volumes:
  duckpad-data:
```

A connection then names `{"from": "file", "name": "pg_prod_password"}` or
`{"from": "env", "name": "DUCKPAD_SECRET_PG_DEV_PASSWORD"}`. Connections cannot
read the master key, even when it is in the same directory. Server folder and
database connections cannot open these locations either: their directories must
exclude the master key file, `DUCKPAD_SECRETS_DIR`, `/proc`, and the home directory
and hidden folders of the account that runs Duckpad.

On Kubernetes, mount a Secret and point `DUCKPAD_SECRETS_DIR` at it. Kubernetes
updates mounted files in place, so a rotated password applies at the next run:

```yaml
containers:
  - name: duckpad
    env:
      - name: DUCKPAD_MASTER_KEY_FILE
        value: /run/duckpad-key/duckpad-master.key
      - name: DUCKPAD_SECRETS_DIR
        value: /run/duckpad-secrets
    volumeMounts:
      - { name: master-key, mountPath: /run/duckpad-key, readOnly: true }
      - { name: connection-secrets, mountPath: /run/duckpad-secrets, readOnly: true }
volumes:
  - name: master-key
    secret: { secretName: duckpad-master-key }
  - name: connection-secrets
    secret: { secretName: duckpad-connection-secrets }
```

## Trusted local mode

For your own trusted projects on a single-user macOS or Windows workstation, run:

```sh
duckpad start --trusted-local
```

SQL and Python still run in a separate worker process, as in the default mode,
but without Landlock filesystem isolation. It supports the normal pipeline,
preview, lineage and export workflow. The terminal prints a notice at startup.
The option applies only to that launch; include it again after restarting.

Authentication, API project permissions and connection grants still apply, but
SQL and extensions run with your operating-system permissions. There is no OS
isolation between SQL, your files, other projects and Duckpad's instance data.
Only run projects and extensions you trust. Do not share this instance or expose
it through a reverse proxy, tunnel or port forwarding.

The CLI accepts only `127.0.0.1` (the default), `localhost` or `::1` as `--host`
with this option. Keep the default isolated mode for shared deployments. A
missing sandbox never enables trusted mode automatically.

## SQL resources

Each branch and environment that runs SQL gets its own DuckDB session in a worker
process, isolated by default and without filesystem isolation in trusted local
mode. By default, DuckDB sizes every session from the server: one thread per
available CPU core, and a memory limit of 80% of the server's memory, both within
Linux cgroup limits when they apply. Intermediate results that exceed the memory limit
spill to temporary files on disk.

Instance admins can set explicit limits in **Instance settings → SQL resources**:

- **Threads per session**: from 1 to 1,024. More threads than CPU cores can help
  queries that mostly wait for remote storage.
- **Memory limit per session**: a size such as `16GB` or `512MiB`, or a share of the
  server's memory such as `50%`.

Leave a field empty to keep DuckDB's automatic value, which the page shows. Each session
restarts with new values at its next run, which computes its results again. Running
executions keep their current values, and no server restart is needed.

These limits apply to each session, not to the whole instance. Sessions keep their
results in memory between runs, and several can run at the same time. On a server
shared by several users or projects, choose a memory limit that lets the sessions
likely to run together fit in the server's memory. Otherwise, the operating system
may stop Duckpad processes when memory runs out. Password sign-ins also take
128 MiB each while the password is checked, at most four at a time.

## Develop from source

Follow the [contributing guide](../CONTRIBUTING.md) for source setup, tool
versions and checks. Installed release wheels already include the interface.

## Accounts and project access

The initial `admin` account manages the instance. Open **Instance settings → Users and permissions** to create individual
accounts, reset passwords, change instance roles, or deactivate/reactivate accounts.
Passwords require at least 12 characters. Users can change their own password in
**Account menu → User settings → Password**; resets and deactivations revoke existing sessions.

**API tokens.** Local and SSO users can create named tokens under **User settings → API tokens**.
The form proposes an expiration date 90 days away; clear it for a token without expiration.
Copy the `dpk_` secret when it is created: it is shown only once, and the database stores
only its hash. Send it as `Authorization: Bearer dpk_…` to use the account's current permissions.
Choose the token's **Access** when you create it: **Full API** opens the whole HTTP API, as automation
clients need, **Agent tools only** opens `/api/agent` and nothing else, where every run waits for a
person's approval in Duckpad, and **Catalog only** opens just the four tools that read published datasets.
Give agents the second kind and chatbots the third; see [external agents](MCP.md#the-human-decision) and
[external chatbots](MCP.md#connect-an-external-chatbot).
Tokens are never accepted from cookies and do not authorize SSH key management or network Git.
Creating, listing, or revoking tokens requires an interactive session, even for administrators.
The list shows access, creation, expiration and last use (updated at most once per minute), and allows revocation.
Changing a password leaves API tokens valid. Deactivation deletes all tokens permanently,
including after reactivation. An SSO account's tokens work only while SSO is enabled.
Instance administrators can list and revoke any account's tokens through its **API tokens** button.

**Service accounts.** Instance administrators use **Add service account** in **Users and permissions**
to supply a name and description. These accounts have no password or SSO identity and cannot
sign in interactively. They are always instance Members, cannot create projects, and may only
be granted Reader or Operator access to existing projects. Administrators create and revoke their tokens
from the account's **API tokens** view. Service Operators can run and cancel Jobs and
scenarios, and deliver scenario webhooks.
Every HTTP-launched run records its requesting account and, when applicable,
the token name; **History** displays this attribution even after the token is revoked.

![Instance administrators manage users, instance roles and active accounts](images/users.png)

- **Instance Admin** manages accounts, configuration, connections and every project.
- **Instance Member** sees only their projects and can create private projects.
  The creator becomes the project's admin.

Project roles form a hierarchy: Reader < Operator < Editor < Project Admin.

| Action | Reader | Operator | Editor | Project Admin |
| --- | :-: | :-: | :-: | :-: |
| View flow, SQL, documentation, history, run logs, results and lineage, including Job results and scenario runs | ✓ | ✓ | ✓ | ✓ |
| Run, cancel or rerun a Job or a scenario | – | ✓ | ✓ | ✓ |
| Run or cancel ad hoc on a branch, for the project or a node | – | – | ✓ | ✓ |
| Edit, create branches, merge, publish and create tags | – | – | ✓ | ✓ |
| Create, edit or delete Jobs and scenarios, change Job versions, manage members and the origin, delete the project | – | – | – | ✓ |

Instance administrators have every project right. Job result worktrees remain
read-only for everyone, including instance administrators. Jobs execute a pinned
tag or an acceptance branch in their own worktree; Operators cannot run arbitrary
branch versions directly. See the [Jobs guide](JOBS.md).

Open a project and select **Project settings** to add users, change roles or
remove access. Every instance and project must retain an active admin. Instance
admins choose the connections authorized for each project on this screen. A project
admin cannot grant connections or promote an instance admin. Readers can copy data
they can see; read access is not an extraction restriction.

![Project users with separate administrator, editor and reader roles](images/project-access.png)

Memberships, password hashes and connection grants remain in instance SQLite,
outside project Git.
See [authorization and execution isolation](ARCHITECTURE.md#authorization-and-execution-isolation)
for deployment requirements and file access boundaries.

## Python node environments

Installing Duckpad also installs the `uv` executable used for project environments.
An instance administrator enables Python in each project's **Python** settings.
Activation gives Python access to the secrets of that project's authorized
connections because SQL and Python share a worker. Source builds require a
separate opt-in; wheels are the default. See [Python nodes](PYTHON.md) for
operator indexes (including an
[on-premises Artifactory](PYTHON.md#use-an-on-premises-artifactory-index)),
offline wheel caches, runtime compatibility and memory limits.

Each uv command that resolves or installs a project's dependencies stops after
`DUCKPAD_PYTHON_SETUP_TIMEOUT_SECONDS`, 900 by default; set a positive whole
number of seconds for slow indexes or large dependencies. `duckpad start` refuses
any other value. `DUCKPAD_PYTHON_TIMEOUT_SECONDS` limits Python node execution
instead (see [execution timeout](PYTHON.md#execution-timeout-and-cancellation)).
