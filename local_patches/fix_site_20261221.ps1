# 官方網站改版（出場日期區間 → 出場起始時間／出場結束時間）修正：先備份 → 改 auto_manifest.py → 只下載今天測試（不寫雲端）
cd C:\excavation
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
Copy-Item auto_manifest.py ("auto_manifest_備份_" + (Get-Date -Format yyyyMMdd_HHmm) + "_官網改版前.py")
@'
import re, sys
p = sys.argv[1] if len(sys.argv) > 1 else "auto_manifest.py"
s = open(p, encoding="utf-8").read()
if "_keep_only_day" in s:
    print("已經更新過，不用再改"); sys.exit(0)
a = s.find("def _date_input(page):")
b = s.find("def set_exit_date(page, d):")
c = s.find("# 找月曆左邊月份的標題")
m = "    dl.value.save_as(out)\n"
if min(a, b, c) < 0 or not (a < b < c) or s.count(m) != 1 or s.count("def _date_input(page):") != 1:
    print("找不到要改的位置，沒有修改任何東西"); sys.exit(1)
legacy = s[b:c].replace("def set_exit_date(page, d):", "def _set_exit_range_legacy(page, d):", 1)
new = '''def _dt_box(page, name):
    """新版官網（2026-12-21 起）：出場起始時間／出場結束時間 兩個欄位。"""
    for loc in (page.get_by_label(name, exact=True), page.get_by_placeholder(name)):
        try:
            if loc.count():
                return loc.first
        except Exception:
            pass
    return None


def _date_ok(val, d):
    # 要是月曆元件真的接受、排好格式的日期（有 / 或 -），不能只是打進去的一串數字
    m = re.match(r"\\s*(\\d{3,4})[/-](\\d{1,2})[/-](\\d{1,2})", val or "")
    if not m:
        return False
    y, mo, dd = (int(x) for x in m.groups())
    return (y == d.year or y + 1911 == d.year) and mo == d.month and dd == d.day


def _set_dt_box(page, box, d):
    """把一個日期時間欄位（月曆＋時間清單）設成 d 12:00（時間不重要，只要日期對）。依序試幾種輸入法，每次都檢查欄位真的變成 d。"""
    tries = [("fill", f"{d:%Y/%m/%d} 12:00"), ("type", f"{d:%Y/%m/%d} 12:00"), ("fill", f"{d:%Y-%m-%d} 12:00"),
             ("fill", f"{d:%Y/%m/%d}"), ("type", f"{d.year - 1911:03d}/{d:%m/%d} 12:00")]
    val = ""
    for how, text in tries:
        try:
            box.click()
            page.wait_for_timeout(250)
            if how == "type":
                box.press("Control+A")
                page.keyboard.type(text, delay=60)
            else:
                box.fill(text)
            page.wait_for_timeout(400)
            page.keyboard.press("Escape")
            box.press("Tab")                      # 離開欄位：格式不對的話月曆元件會還原，下面就會檢查出來
            page.wait_for_timeout(300)
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            val = box.input_value() or ""
            if _date_ok(val, d):
                return val
        except Exception:
            pass
    raise RuntimeError(f"欄位設不成 {d:%Y/%m/%d}，目前是「{val}」")


def set_exit_date(page, d):
    """出場日期篩選設成 d 前一天 ~ d 後一天（多抓的前後天，下載後會刪掉，只留 d 當天）。
    新版官網設不成功時：重設查詢條件、不篩日期全部匯出，一樣只留 d 當天，不會少抓。"""
    start, end = _dt_box(page, "出場起始時間"), _dt_box(page, "出場結束時間")
    if start is None or end is None:
        return _set_exit_range_legacy(page, d)
    try:
        v1 = _set_dt_box(page, start, d - timedelta(days=1))
        v2 = _set_dt_box(page, end, d + timedelta(days=1))
        log(f"    出場時間篩選：{v1} ~ {v2}")
    except Exception as e:
        log(f"    ⚠️ 出場時間篩選設不成功（{e}），改成不篩日期全部匯出")
        page.get_by_role("button", name="重設查詢條件").first.click()
        settle(page)
        set_status_all(page)
        for bx in (start, end):
            if (bx.input_value() or "").strip():
                bx.fill("")
                page.keyboard.press("Escape")
        if any((bx.input_value() or "").strip() for bx in (start, end)):
            raise RuntimeError("出場時間篩選設不成功，也清不掉")


def _keep_only_day(path, d):
    """匯出的 CSV 只留出場日期＝d 的列（其餘是前後天或未出場），檔案內容其他不動。"""
    for enc in ("utf-8-sig", "big5", "cp950"):
        try:
            raw = pd.read_csv(path, encoding=enc, dtype=str, keep_default_na=False)
            break
        except UnicodeDecodeError:
            continue
    else:
        return
    if "出場日期" not in raw.columns:
        return
    keep = pd.to_datetime(raw["出場日期"], errors="coerce").dt.date == d
    if not keep.all():
        raw[keep].to_csv(path, index=False, encoding="utf-8-sig")


'''
s = s[:b] + new + legacy + s[c:]
s = s.replace(m, m + "    _keep_only_day(out, d)\n", 1)
open(p, "w", encoding="utf-8").write(s)
print("auto_manifest.py 已更新（新版出場起始／結束時間欄位）")
'@ | Set-Content -Encoding utf8 _patch_date.py
py -3.12 _patch_date.py
$code = $LASTEXITCODE
Remove-Item _patch_date.py
if ($code -ne 0) { throw "更新失敗，auto_manifest.py 沒有被修改" }
py -3.12 -c "import auto_manifest; print('載入正常')"
Write-Host "`n===== 測試：只下載今天的聯單（不寫雲端）=====" -ForegroundColor Cyan
$ErrorActionPreference = "Continue"
py -3.12 auto_manifest.py --download-only --date (Get-Date -Format yyyy-MM-dd)
