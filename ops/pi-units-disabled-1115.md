# Pi journald and units (#1115)

Checked on prism-gateway on 2026-12-29 at about 21:04 ET.

Unit-state backup: `/home/prism-agent/backups/units-pre-1115-20261229-210350.txt` (system and user unit files, failed units, and activating/auto-restart units).

## Disabled units

None. No unit file was deleted, and no unit was disabled or restarted.

Before and after the check, neither system nor user systemd had failed units or units in auto-restart.

## Journal

`/etc/systemd/journald.conf.d/60-persistent.conf` was already installed on 2026-10-14 for #1115. `deploy/journald.conf.d/60-persistent.conf` is a byte-identical copy. It overrides the Raspberry Pi default `/usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf`.

- `Storage=persistent`
- `SystemMaxUse=500M`
- `SystemKeepFree=2G`
- `MaxRetentionSec=30day`

Root filesystem: 29G, 83% used, 5.0G available. The persistent journal already occupied 502M, so keeping this cap used no additional disk. 500M is about 1.7% of the filesystem, and `SystemKeepFree=2G` makes journald preserve free space. The journal contained entries for every day from 2026-12-14 through 2026-12-29 and survived several reboots, including the 2026-12-27 boot. Lowering the cap to 200M would delete retained logs and could drop retention below the 7 days required by #1115.

The existing configuration was left unchanged, and systemd-journald was not restarted.

### Install on a fresh host

```bash
sudo install -d -m 0755 /etc/systemd/journald.conf.d
sudo install -m 0644 deploy/journald.conf.d/60-persistent.conf /etc/systemd/journald.conf.d/60-persistent.conf
sudo install -d -m 2755 -o root -g systemd-journal /var/log/journal
sudo systemctl restart systemd-journald
journalctl --disk-usage
```

### Rollback

```bash
sudo rm /etc/systemd/journald.conf.d/60-persistent.conf
sudo systemctl restart systemd-journald
```

Removing the drop-in restores the volatile Raspberry Pi default. It does not delete existing files in `/var/log/journal`.

## Units left alone

| Unit | Evidence |
|---|---|
| `oomwoo-dashboard.service` | Active and running since 2026-12-27 09:46 ET; NRestarts=0. The October crash loop is gone. |
| `pi-heartbeat.service` / `.timer` | Healthy oneshot every minute; NRestarts=0. |
| `prune-stale-worktrees.service`, `grok-auth-keepalive`, `fcc-tailscale-serve.service` | Previously reported as failed; all now report Result=success. fcc-tailscale-serve is active. |
| `ceremony-clock@eng-gate-sweep.service` and `ceremony-clock-eng-gate.timer` | The main kick is accepted, but the final ExecStartPost exits with status 2 about once an hour (23 failures in 24h). Restart=no, NRestarts=0. It still performs useful work, so it was left for a separate fix. |
| `landus-demo.service` | NRestarts=2 from startup at the 2026-12-27 boot; active since then, no failures in 24h. |
| `auto-fleet-turo-writer.service`, `booking-alert.service`, `workflow-dashboard.service`, `youtube-groom.service` | Earlier intermittent or boot-related failures; no failures in the last 24h and currently not looping. |
| FitDash, workspace-sync, financial-command, rh-refresh, fund-manager, gateway, IoT, bland-relay, SMS relay and their timers | Protected. workspace-sync had 2 failures in 24h but is not crash-looping. |

## Deferred

- **bland-relay access log.** Both handlers in `deploy/bland-relay/relay_http.py` still silence `log_message`. Adding per-request logging requires changing the relay code, installing it under `~/bin`, and restarting bland-relay. Not done.
- **systemd start limits.** `StartLimitIntervalSec` / `StartLimitBurst` were not added to units.
