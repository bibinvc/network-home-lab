# Storage mapping checks for Linux and Windows

A workstation gets rebuilt before a research run. Can the operator tell whether the machine points to the right dataset, share and scratch disk? This small Python backend compares a plan with client snapshots and reports the differences for each mount. The included scenario uses synthetic records.

| Client | Expected location | Evidence in the example |
| --- | --- | --- |
| Linux | `/data` | Read-only NFS export for reference data |
| Linux | `/team` | Read/write CIFS/SMB team share |
| Linux | `/scratch` | iSCSI disk identified by target IQN and LUN 0 |
| Windows | `R:` | SMB drive mapping, access mode unknown |

## Try the example

Use Python 3.10 or later in this directory. The Python code uses only the standard library. PowerShell 7 runs the optional mocked Windows test.

```sh
python3 storage_check.py
python3 -m unittest -v
```

The example returns `ok=true` with three `match` results and one `mapping_only`. The latter means that the plan asked to verify the mapping alone. To see the difference, require write access on the Windows drive in a copy of the input.

```sh
python3 -c "import json; d=json.load(open('example.json')); d['plan'][1]['mounts'][0]['mode']='rw'; print(json.dumps(d))" > review.json
python3 storage_check.py --input review.json
```

The result changes to `review_access` and the command exits with code 1. Seeing a mapped drive gives no evidence that the current user can write a file.

## Use local snapshots

Collect metadata only on machines you administer. Keep plans, snapshots and reports private. They may disclose mount paths, server names and storage identifiers. Use machine aliases and avoid credentials. JSON files other than the synthetic example are ignored by Git in this directory.

On a Linux client such as Debian, Ubuntu or Red Hat, run

```sh
python3 collect_linux.py lab-linux > linux.json
```

On Windows with the SmbShare module, run

```powershell
./collect_windows.ps1 -AliasName lab-windows | Set-Content -Encoding utf8 windows.json
```

Save the array under `plan` in [example.json](example.json) as `plan.json` and adapt the hosts and mappings to your lab. Bring the UTF-8 files to one local folder and run

```sh
python3 storage_check.py --plan plan.json --snapshots linux.json windows.json
```

Each host object has a unique `host`, an `os` of `linux` or `windows` and an array called `mounts`. A mapping contains `protocol`, `source`, `mount` and `mode`. Plan modes are `ro`, `rw` and `any`. Observations use `ro`, `rw` and `unknown`. Host aliases and SMB sources are case-insensitive. NFS export paths and Linux mount points retain case. The checker rejects duplicate mount points.

| Result | Operator action |
| --- | --- |
| `match` or `mapping_only` | Check whether the agreed scope also requires an application-level test. |
| `no_snapshot` or `missing` | Check whether the client reported at all, then check the mount and collector coverage. |
| `unplanned` or `wrong_source` | Confirm the intended share, export or IQN and LUN before using the data. |
| `wrong_mode` or `review_access` | Review the requested mode with the service owner. |

Exit codes are 0 for a matching plan, 1 for discrepancies or pending review and 2 for invalid input.

## Local API

Start `python3 storage_check.py --serve`. From another terminal in this directory, send a combined JSON document.

```sh
curl -sS -H 'Content-Type: application/json' --data-binary @example.json http://127.0.0.1:8765/check
```

The endpoint accepts up to 512 KiB on loopback. A valid comparison returns HTTP 200. Check the response's `ok` value for drift. Use this unauthenticated demo only on a trusted local machine.

## Scope of verification

- Linux reads root mounts in `/proc/self/mountinfo` and matches direct iSCSI disks or partitions against `/dev/disk/by-path`. The collector skips ambiguous device identities, layered LVM or multipath arrangements and non-decimal LUN encodings.
- Windows reports connected SMB drive letters in the current session. It leaves access mode unknown and makes no inference about iSCSI disks.
- The collectors read metadata. They perform no storage provisioning, mounting, remote probing or file writes to shares. Mount flags alone cannot establish effective permissions, data integrity, throughput or availability.
- Automated checks use synthetic mount records and a mocked Windows provider. Live SAN/NAS testing remains a separate step.
