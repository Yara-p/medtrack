"""把 tests/fixtures/private/ 里的样本全部导入测试环境，并跑完识别（OCR + 本地模型），打开网站就能直接核对。

只在测试环境运行（BENCH_MODE=1，且不是 data/health.db），绝不碰正式数据：
    $env:DATABASE_URL="sqlite:///./data/bench.db"
    $env:UPLOAD_DIR="./uploads_bench"; $env:BENCH_MODE="1"
    python -m scripts.init_db
    python -m scripts.bench_seed

- 每个文件一份检查单（PDF 整份一份）；已经导入过的文件跳过（记在 <UPLOAD_DIR>/bench_seeded.json），中断后可重跑。
- 测试库里只有一个账户时放在这个账户下；否则放在 bench 账户下（第一次运行时生成密码，写在 <UPLOAD_DIR>/bench_login.txt）。成员“测试”（没有成员时新建）。
- 识别是一份一份按顺序跑的，大约每页半分钟；不需要网站开着（但 Ollama 要开着）。
"""
import json
import secrets
import sys
import time
from pathlib import Path

from sqlmodel import Session, select

from app.config import BASE_DIR, settings
from app.db import engine, init_db
from app.enums import Gender, ReportStatus
from app.models import FamilyMember, Report, User
from app.routers.reports import UploadError, _add_pages, _parse_image, _parse_pdf
from app.security import hash_password
from app.services import pdfs as pdfsvc
from app.services import pipeline
from app.services.uploads import remove_dir, report_dir, sorted_pages

SAMPLES = BASE_DIR / "tests" / "fixtures" / "private"
SUFFIXES = {".jpg", ".jpeg", ".png", ".pdf"}
USERNAME = "bench"


def _guard() -> None:
    if not settings.bench_mode or "health.db" in settings.database_url:
        sys.exit("只能在测试环境运行：请先设置 BENCH_MODE=1 和单独的 DATABASE_URL（不能是 health.db），见文件开头的说明")


def _account(s: Session) -> tuple[User, FamilyMember]:
    """测试库里只有一个账户（你在测试网站上注册的）→ 用它；否则用（或新建）bench 账户。"""
    users = s.exec(select(User)).all()
    user = users[0] if len(users) == 1 else next((u for u in users if u.username == USERNAME), None)
    if user is None:
        password = secrets.token_urlsafe(9)
        user = User(username=USERNAME, password_hash=hash_password(password))
        s.add(user)
        s.commit()
        (settings.upload_dir / "bench_login.txt").write_text(
            f"测试环境登录\n用户名：{USERNAME}\n密码：{password}\n", encoding="utf-8")
        print(f"已建测试账户 {USERNAME}，密码写在 {settings.upload_dir / 'bench_login.txt'}")
    member = s.exec(select(FamilyMember).where(FamilyMember.user_id == user.id)).first()
    if member is None:
        member = FamilyMember(user_id=user.id, name="测试", gender=Gender.female, relation="本人")
        s.add(member)
        s.commit()
    return user, member


def _import(s: Session, user: User, member: FamilyMember, path: Path) -> Report:
    data = path.read_bytes()
    parsed = (_parse_pdf(data, path.name, settings.max_pdf_pages) if pdfsvc.is_pdf(data)
              else [_parse_image(data, path.name)])
    report = Report(user_id=user.id, member_id=member.id, status=ReportStatus.uploaded)
    s.add(report)
    s.flush()
    try:
        _add_pages(s, report, parsed, 1)
        s.commit()
    except Exception:
        s.rollback()
        remove_dir(report_dir(report))
        raise
    s.refresh(report)
    return report


def main() -> None:
    _guard()
    init_db()
    seeded_file = settings.upload_dir / "bench_seeded.json"
    seeded = json.loads(seeded_file.read_text(encoding="utf-8")) if seeded_file.exists() else {}
    files = sorted(p for p in SAMPLES.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES)
    todo = [p for p in files if p.name not in seeded]
    print(f"样本 {len(files)} 个，已导入 {len(files) - len(todo)} 个，这次导入 {len(todo)} 个")
    with Session(engine) as s:
        user, member = _account(s)
        for n, path in enumerate(todo, 1):
            t0 = time.time()
            try:
                report = _import(s, user, member, path)
            except UploadError as e:
                print(f"[{n}/{len(todo)}] {path.name}：跳过（{e}）")
                continue
            pipeline.prepare_pages(sorted_pages(report))
            pipeline.mark_started(s, report)
            rid = report.id
            pipeline.process_report(rid)  # 同步跑完：OCR → 本地模型 → 校验
            s.expire_all()
            report = s.get(Report, rid)
            seeded[path.name] = rid
            seeded_file.write_text(json.dumps(seeded, ensure_ascii=False, indent=1), encoding="utf-8")
            items = len((report.draft_json or {}).get("items") or [])
            state = "可以核对" if report.status == ReportStatus.pending_review else f"失败：{report.error_message}"
            print(f"[{n}/{len(todo)}] {path.name} → 检查单 #{rid}，{items} 项，{time.time() - t0:.0f} 秒，{state}", flush=True)
    print(f"完成。启动测试环境网站后用 {user.username} 登录，在“上传检查单”列表里逐份核对。")


if __name__ == "__main__":
    main()
