"""准确率统计 /bench：只在测试环境（.env 或环境变量 BENCH_MODE=1）里可用，正式网站 404。

用法：在测试环境里照常上传检查单，在核对页把识别错的逐项改对、删掉多出来的、补上漏掉的，点“确认提交”；
这里按“修改前（系统识别）”和“修改后（标准答案）”统计。统计逻辑见 services/bench.py。
"""
import json
import shutil
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.config import BASE_DIR, settings
from app.db import get_session
from app.deps import render, require_user
from app.models import Report, User
from app.services import bench as bsvc
from app.services.uploads import original_path, pdf_source_path, sorted_pages

router = APIRouter(prefix="/bench", tags=["准确率统计"])
EXPORT_DIR = BASE_DIR / "tests" / "fixtures" / "private" / "bench"  # 已在 .gitignore 里


def _bench_on() -> None:
    if not settings.bench_mode:
        raise HTTPException(status_code=404, detail="页面不存在")


def _reports(session: Session, user: User) -> list[Report]:
    rows = session.exec(select(Report).where(Report.user_id == user.id).order_by(Report.id)).all()
    return [r for r in rows if bsvc.is_benchable(r.draft_json)]


@router.get("", dependencies=[Depends(_bench_on)])
def bench_page(request: Request, msg: str = "", user: User = Depends(require_user),
               session: Session = Depends(get_session)):
    rows = []
    for r in _reports(session, user):
        sc = bsvc.score_report(r.draft_json)
        rows.append({"report": r, "score": sc, "sum": bsvc.totals([sc]).summary()})
    total = bsvc.totals([row["score"] for row in rows]).summary()
    return render(request, "bench.html", session, user, rows=rows, total=total, msg=msg,
                  export_dir=EXPORT_DIR)


@router.get("/{report_id}", dependencies=[Depends(_bench_on)])
def bench_report(report_id: int, request: Request, user: User = Depends(require_user),
                 session: Session = Depends(get_session)):
    report = session.get(Report, report_id)
    if report is None or report.user_id != user.id or not bsvc.is_benchable(report.draft_json):
        raise HTTPException(status_code=404, detail="检查单不存在或还没有确认")
    sc = bsvc.score_report(report.draft_json)
    problems = [s for s in sc.items if s.kind != "ok"]
    alarms = [s for s in sc.items if s.kind == "ok" and s.flagged]
    return render(request, "bench_report.html", session, user, report=report, score=sc,
                  sum=bsvc.totals([sc]).summary(), problems=problems, alarms=alarms,
                  field_labels=bsvc.FIELD_LABELS, reason_labels=bsvc.REASON_LABELS)


@router.post("/export", dependencies=[Depends(_bench_on)])
def bench_export(user: User = Depends(require_user), session: Session = Depends(get_session)):
    """把确认过的检查单（原图 + 标准答案 + 当时的识别结果）存到 tests/fixtures/private/bench/，
    以后改了识别流程可以用同样的图重跑对比。已有的同一份会被覆盖。"""
    reports = _reports(session, user)
    for r in reports:
        d = EXPORT_DIR / f"r{r.id}"
        d.mkdir(parents=True, exist_ok=True)
        pages, pdfs = [], set()
        for img in sorted_pages(r):
            src = pdf_source_path(img)
            if src is not None:  # PDF：存原件一次，页码记 PDF 里的页序
                if src.name not in pdfs and src.exists():
                    shutil.copy2(src, d / src.name)
                    pdfs.add(src.name)
                pages.append({"page_no": img.page_no, "file": src.name})
                continue
            o = original_path(img)
            name = f"p{img.page_no:02d}{o.suffix.lower()}"
            if o.exists():
                shutil.copy2(o, d / name)
            pages.append({"page_no": img.page_no, "file": name})
        record = {"report_id": r.id, "exported_at": datetime.now().isoformat(timespec="seconds"),
                  "pages": pages, **bsvc.expected_record(r.draft_json)}
        (d / "expected.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = bsvc.totals([bsvc.score_report(r.draft_json) for r in reports]).summary()
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    (EXPORT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return RedirectResponse(f"/bench?msg=exported{len(reports)}", status_code=303)
