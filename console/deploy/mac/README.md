# The Google Maps console on the Mac minis (gmap and gmap2)

Two consoles, one on each Mac mini, so Google Maps keeps working when either
Mac is down:

```
                    ┌─► gmap.getcdn.link  ─ M6's tunnel     ─► console on the M6     ─┬─► M6 scraper      http://127.0.0.1:8000              first
 GET.ride ──────────┤   (Google Maps server 1)    127.0.0.1:8300                      └─► M4 Pro scraper  http://100.119.120.30:8110 (Tailscale) second
 (Google Maps       │
  servers)          └─► gmap2.getcdn.link ─ M4 Pro's tunnel ─► console on the M4 Pro ─┬─► M6 scraper      http://100.75.109.86:8000 (Tailscale)
                        (Google Maps server 2)    127.0.0.1:8089                      └─► M4 Pro scraper  http://127.0.0.1:8110
```

- **Every day:** GET.ride asks `gmap.getcdn.link`, the console on the M6,
  which asks the M6's own scraper first and the M4 Pro's over Tailscale if the
  M6's fails or is busy.
- **M6 down** (off, asleep, its tunnel down): `gmap.getcdn.link` doesn't
  answer, so GET.ride asks its second Google Maps server,
  `gmap2.getcdn.link`, the console on the M4 Pro.
- **M4 Pro down:** nothing changes for fares; the M6 console only loses its
  second server.

The NAS's scraper and console were replaced by the M4 Pro on 21 Dec 2026 (the NAS
scraper is stopped; its set-up is in [`../../README.md`](../../README.md)).

This page sets up either Mac. On the **M4 Pro**, GET.route already uses ports
8000, 8088 and 8100–8108, so there the scraper is on `8110` and the console
on `8089` (`GM_PORT`), with `GM_PUBLIC_URL=https://gmap2.getcdn.link`; use
those wherever this page says 8000, 8300 and `gmap.getcdn.link`.

**On the M4 Pro the repository is `~/srv/gmap-console/repo`**, not
`~/traffic-scraper`: the console runs from `~/srv/gmap-console/repo/console`.
Use that path wherever this page says `~/traffic-scraper`. To see the M4 Pro
console's version:

```bash
git -C ~/srv/gmap-console/repo log --oneline -1
```

The two consoles don't share anything: each has its own apps and keys,
servers, request log, users and audit trail. A change in one (a new app, a
new scraper key) is made in the other too.

It runs straight on macOS, like the scraper on this Mac (`deploy/mac` in the
repository), started by launchd at login. It listens on this Mac only
(`127.0.0.1:8300`); the Mac's Cloudflare Tunnel brings `gmap.getcdn.link` to
it. That is the tunnel the Mac already runs for GET.route's console
(`GET.route Mac`), so no new tunnel is needed.

**Keep it a login service** (`~/Library/LaunchAgents`, as below), not a
system service in `/Library/LaunchDaemons`. macOS only lets Python reach
other machines with the user's **Local Network** permission (System Settings
› Privacy & Security › Local Network › Python), and a system service doesn't
get it.

**The other Mac through Tailscale, not the office network.** Even with that
permission, Python under launchd gets "No route to host" for office
addresses (`192.168.0.…`), while the same request from Terminal works. A
Tailscale address (`100.…`) isn't "local network" to macOS, so each console
asks the other Mac's scraper there: the M6 is `100.75.109.86`, the M4 Pro
`100.119.120.30` (`tailscale ip -4` on each).

## 1. Install it (on the Mac)

The repository is already in `~/traffic-scraper` from the scraper's set-up
(`deploy/mac/README.md`), and the scraper answers on
`http://127.0.0.1:8000/health`. Update it:

```bash
cd ~/traffic-scraper && git pull
```

Then the console's own Python packages:

```bash
cd ~/traffic-scraper/console && python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt && echo installed
```

(It needs Python 3.10 or later: `python3 --version`.)

## 2. Its settings

This makes the admin token and the secret key on the Mac, without showing
them:

```bash
cd ~/traffic-scraper/console/deploy/mac && printf 'GM_ADMIN_TOKEN=%s\nGM_SECRET_KEY=%s\nGM_PUBLIC_URL=https://gmap.getcdn.link\nGM_PORT=8300\n' "$(openssl rand -hex 32)" "$(openssl rand -base64 32)" > .env && chmod 600 .env && echo made
```

Port 8300 must be free (nothing printed):

```bash
lsof -nP -iTCP:8300 -sTCP:LISTEN
```

If something uses it, change `GM_PORT` in `.env` and use that port below.

## 3. Start it at login

```bash
mkdir -p ~/traffic-scraper/console/deploy/mac/logs && sed "s|/Users/YOU/traffic-scraper|$HOME/traffic-scraper|g" ~/traffic-scraper/console/deploy/mac/com.getride.gmap-console.plist > ~/Library/LaunchAgents/com.getride.gmap-console.plist && launchctl load -w ~/Library/LaunchAgents/com.getride.gmap-console.plist
```

```bash
sleep 5; curl -s http://127.0.0.1:8300/health; echo
```

It answers `{"status":"degraded","servers":0,"servers_online":0}` until it
has servers (step 5).

## 4. The address

Cloudflare Zero Trust › Networks › Tunnels › **GET.route Mac** (the tunnel
the Mac already runs) › Public hostnames › **Add**: `gmap.getcdn.link` →
**HTTP** `localhost:8300`.

Then Zero Trust › Access › Applications: protect `gmap.getcdn.link` with path
`admin*`, as for `waze.getcdn.link`, so only your team reaches the sign-in
page. The API itself needs an app key for every call.

From anywhere: `https://gmap.getcdn.link/health` answers
`{"status":"degraded",...}` for now.

## 5. Set the console up

Open `https://gmap.getcdn.link/admin` (or on the Mac,
`http://127.0.0.1:8300/admin`). **Use admin token instead**, and paste the
token:

```bash
grep ^GM_ADMIN_TOKEN ~/traffic-scraper/console/deploy/mac/.env | cut -d= -f2 | tr -d '\n' | pbcopy && echo "token copied"
```

1. **Admins:** your own user, role owner. From then on sign in with it.
2. **Servers**, in this order:
   - **This Mac's scraper** (e.g. "Mac scraper" on the M6):
     `http://127.0.0.1:8000` (`8110` on the M4 Pro), with its key:

     ```bash
     grep ^ROUTE_API_KEY ~/traffic-scraper/deploy/mac/.env | cut -d= -f2 | tr -d '\n' | pbcopy && echo "key copied"
     ```
   - **The other Mac's scraper** (e.g. "M4 Pro scraper" on the M6): its
     Tailscale address and port, `http://100.119.120.30:8110` for the M4 Pro,
     `http://100.75.109.86:8000` for the M6, with that scraper's key (from
     its own `.env`, copied on that Mac as above). Check from this Mac with
     the console's own Python; it should answer `"component": "scraper"`
     (an answer with `"service": "get.route"` is GET.route, not this scraper):

     ```bash
     ~/traffic-scraper/console/.venv/bin/python -c "import httpx; print(httpx.get('http://100.119.120.30:8110/health', timeout=5).text)"
     ```

   **Test** each.
3. **Apps:** `GET.ride fares`, **Create key**, and copy it for step 6.

## 6. GET.ride

Admin › Settings › Fare AI provider › Google Maps servers:

1. **Add**: `https://gmap.getcdn.link` with the key from step 5.3. **Test**.
2. **Add**: `https://gmap2.getcdn.link` with the M4 Pro console's GET.ride key
   (made in its step 5.3). **Test**.
3. Order: `gmap.getcdn.link` first (**Ask earlier**), `gmap2` second.
4. **Save changes**.

GET.ride never calls a scraper directly, and the scrapers have no public
hostname: only the two consoles do.

## Check it

- `https://gmap.getcdn.link/health` and `https://gmap2.getcdn.link/health`
  both answer `"status":"ok"`.
- Each console's `/health` shows `"servers":2,"servers_online":2`.
- A fare in GET.ride shows in the M6 console's **Request log**
  (`gmap.getcdn.link/admin`), answered by the M6 scraper.
- Logs: `~/traffic-scraper/console/deploy/mac/logs/console.log`.
- Update: in the console, **Changelog › Check for updates › Update and
  restart** (the owner and admins). It updates the console and the Mac's
  scraper together, restarts both, and goes back if the new version doesn't
  start. From the terminal instead:

  ```bash
  cd ~/traffic-scraper && git pull && console/.venv/bin/pip install -q -r console/requirements.txt && launchctl kickstart -k gui/$(id -u)/com.getride.gmap-console && launchctl kickstart -k gui/$(id -u)/my.getride.traffic-scraper
  ```

- Back up `~/traffic-scraper/console/deploy/mac/data/` with `.env` next to
  it (Time Machine covers both); without `GM_SECRET_KEY` the scrapers' keys
  in the database can't be read.
