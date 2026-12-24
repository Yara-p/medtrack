# Operations and privacy

## Configuration

Keep local settings in `.env` at the project root. Environment variables override the file. Full defaults are in [app/config.py](../app/config.py).

| Setting | Purpose |
| --- | --- |
| `SECRET_KEY` | Random signing secret. Changing it invalidates current sign-ins. |
| `DATABASE_URL`, `UPLOAD_DIR` | SQLite file and private document directory |
| `LLM_BASE_URL`, `LLM_MODEL` | Ollama endpoint and model for extraction |
| `ASSISTANT_MODEL` | Optional separate assistant model |
| `INVITE_CODE` | Restrict registration. Local mode allows open registration when empty. |
| `COOKIE_SECURE` | Set to 1 for HTTPS deployments. |
| `BENCH_MODE` | Keep disabled for normal use. Use separate data and upload paths for benchmarks. |

## Access from another device

The [quick start](../README.md) is limited to the host computer. For trusted LAN use, configure an invitation code and restrict access to trusted devices. With mkcert installed and its local CA trusted, run the following from the repository root.

```powershell
.\scripts\make_cert.ps1
.\scripts\start.ps1
```

The normal launcher listens on all interfaces over HTTPS on port 8443. The client device must trust the issuing CA. Keep all private keys on the host. The `-Http` option disables TLS. The `-Public` option is intended for a separately configured public tunnel. Avoid public access for family records.

Docker Compose uses the host database, uploads, certificates and Ollama service. Initialize the database and generate certificates first. Run `docker compose up -d --build` from the project root. Stop the native server before using Docker with the same database.

## Backup and restore

For a consistent snapshot, stop uploads and processing first. Choose a dedicated encrypted backup directory. The script copies the database and uploads and prunes older date-named directories inside the destination.

```powershell
.\.venv\Scripts\python.exe -m scripts.backup --dest "D:\MedTrackBackups" --keep 14
```

To restore, stop the server and preserve the current files separately. Restore the database and uploads from the same snapshot to their configured paths. Start the app and check both confirmed values and original documents. Test recovery on a separate copy before relying on a backup.

The database includes assistant messages and attached context. Browser caches, downloads, prior backups and shared PDFs can retain copies after a report is deleted. Keep those copies protected too.
