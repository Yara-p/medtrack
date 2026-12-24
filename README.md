# MedTrack 医迹

MedTrack turns family lab reports and imaging reports into a searchable health history. Import a photo or PDF, check extracted values against the source, and compare confirmed results across visits. The interface is in Chinese and supports Chinese reports and selected English MyChart layouts.

医迹用于整理家庭成员的检查记录。上传照片或 PDF 后，先对照原件核对，再查看指标趋势、影像报告中的测量值、用药记录和阶段总结。也可以手动录入结果。

## How it works

1. **Import** a report or enter measurements manually. MedTrack reads embedded PDF text where available and uses PaddleOCR for scanned pages.
2. **Review** the draft. Local extraction rules and Ollama help identify results. Check the patient, dates, units and reference intervals before confirming.
3. **Compare** confirmed values alongside each report’s reference range, medication history and health events. Export selected trends as a PDF or ask the local assistant about selected records.

MedTrack is a record organizer. Verify results against the original document and discuss medical decisions with a clinician.

## Run on one computer

Use Python 3.13 and PowerShell from the project root. The first setup requires downloads. For AI features, install Ollama, start it locally and run `ollama pull qwen3.5:9b`. OCR models may download on first use.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; p=Path('.env.example').read_text(encoding='utf-8'); open('.env','x',encoding='utf-8').write(p.replace('请替换为一串随机字符', secrets.token_urlsafe(48)))"
.\.venv\Scripts\python.exe -m scripts.init_db
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [MedTrack](http://127.0.0.1:8000), register and add a family member. The setup command creates a new `.env` and refuses to overwrite an existing one. Skip it on subsequent launches. For normal restarts, run just the last command.

## Privacy

The default database is `data/health.db`. Original documents and derived images are in `uploads/`. These files and the default backups are **unencrypted by the application**. Use a protected device and encrypted backup storage. A Git clone contains only the software and reference data.

Keep `LLM_BASE_URL` local. Changing it can send report content or chat context to another server. The quick start listens only on this computer. The LAN launcher and Docker configuration allow broader access. Read the [operations guide](docs/operations.md) before using them.

## Development

- [Project architecture and tests](docs/development.md)
- [Configuration, deployment and backup](docs/operations.md)
- [Configuration template](.env.example)

从项目根目录运行测试。真实检查单的 OCR 测试默认关闭，请勿把个人检查单、日志或备份提交到 Git。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
