# -*- coding: utf-8 -*-
"""
湖南工业大学 教务系统爬虫共享核心模块
====================================

包含与浏览器引擎无关的全部核心逻辑：
  - 延迟依赖加载与离线 --help 支持
  - Cookie 持久化与校验
  - WAF 自动重试会话 (WafSession)
  - 凭据优先级解析与交互式引导
  - CAS + SSO 直连登录
  - 课表、考试安排、课程成绩、学期信息抓取与解析
  - 通用动态分页与调试路径安全校验
  - CLI 参数解析、输出路径校验、脱敏异常处理与主流程编排
"""

import re
import sys
import os
import json
import getpass
import inspect
import tempfile
import time
import types
import argparse
import math
import traceback
from datetime import datetime, timedelta
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

# ----------------------------------------------------------------------------
# 配置区
# ----------------------------------------------------------------------------
USERNAME = ""           #学号（登录智慧工大的，手机号好像也行）必填
PASSWORD = ""           #密码（智慧工大密码）必填


def _get_default_term() -> str:
    today = datetime.now()
    year = today.year
    month = today.month
    if month >= 9 or month == 1:
        acad_year_start = year - 1 if month == 1 else year
        semester_num = 1
    else:
        acad_year_start = year - 1
        semester_num = 2
    return f"{acad_year_start}-{acad_year_start + 1}-{semester_num}"


TERM     = _get_default_term() #可以不用改，改的话格式类似"2025-2026-2"
WEEK     = ""           #可以不用改，输入账号密码会自己爬取，改的话格式类似"第13周"
KBJCMSID = ""           #节次时间模式 id，通常不需要改，留空走默认。部分特殊学期可能需要指定，如"2024-2025-1"的默认是模式1，但如果你发现节次时间不对，可以尝试改成"2"或"3"看看。

CAS_LOGIN   = "https://mycas.hut.edu.cn/cas/login"
SSO_ENTRY   = "http://jwxt.hut.edu.cn/jsxsd/sso.jsp"
JWXT_BASE   = "http://jwxt.hut.edu.cn/jsxsd"
KB_API      = JWXT_BASE + "/xskb/xskb_list.do"
EXAM_API    = JWXT_BASE + "/xsksap/xsksap_list.do"
GRADE_API   = JWXT_BASE + "/kscj/cjcx_list.do"
MAIN_PAGE   = JWXT_BASE + "/framework/xsMainV.htmlx"
WEEK_API    = JWXT_BASE + "/xskb/jxzlzc_xnxq_ajax"

# Cookie 缓存文件路径（~/.hut_session.json）
SESSION_FILE = Path.home() / ".hut_session.json"
# Cookie 有效期（秒）：4 小时，超过则重新登录
SESSION_TTL = 4 * 3600

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
SECTIONS = [
    {"name": "第一大节", "jc": "1-2",  "time": "08:00~09:40"},
    {"name": "第二大节", "jc": "3-4",  "time": "10:00~11:40"},
    {"name": "第三大节", "jc": "5-6",  "time": "14:00~15:40"},
    {"name": "第四大节", "jc": "7-8",  "time": "16:00~17:40"},
    {"name": "第五大节", "jc": "9-10", "time": "19:00~20:40"},
]

# 中文数字 -> 阿拉伯数字（用于解析"第十三周"）
_CN_NUM = {"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10,
           "十一":11,"十二":12,"十三":13,"十四":14,"十五":15,"十六":16,"十七":17,"十八":18}

# 引擎级可参数化文案与行为（由各引擎入口脚本在 bind_entrypoint 中覆盖）
BROWSER_ENGINE_NAME = "浏览器"
CLI_DESCRIPTION = "湖南工业大学教务爬虫"
AUTO_INSTALL_BASE_DEPS = False


def _ensure_base_dependencies():
    """在参数解析后检测并加载基础第三方依赖（requests / bs4 / pycryptodome）。"""
    global requests, BeautifulSoup, WafSession
    installer = globals().get("check_and_install_base_dependencies")
    if AUTO_INSTALL_BASE_DEPS and callable(installer):
        installer()
        if requests is None or BeautifulSoup is None:
            import importlib
            importlib.invalidate_caches()
        if requests is None:
            import requests as _requests
            requests = _requests
            if not issubclass(WafSession, requests.Session):
                WafSession = _build_waf_session_class(requests.Session, globals())
        if BeautifulSoup is None:
            from bs4 import BeautifulSoup as _BeautifulSoup
            BeautifulSoup = _BeautifulSoup
        return

    missing = []
    if requests is None:
        missing.append("requests")
    if BeautifulSoup is None:
        missing.append("beautifulsoup4")
    if missing:
        print(
            f"[!] 缺少基础运行依赖包: {', '.join(missing)}。"
            "请先运行: pip install -r selenium/requirements.txt",
            file=sys.stderr,
        )
        sys.exit(1)


# ============================================================================
# 一、Cookie 持久化
# ============================================================================

def save_cookies(cookies: dict):
    """把 cookie 字典 + 时间戳写到本地缓存文件。"""
    data = {"ts": time.time(), "cookies": cookies}
    session_path = os.fspath(SESSION_FILE)
    if os.path.islink(session_path):
        raise OSError(f"拒绝写入符号链接: {session_path}")

    parent_dir = os.path.dirname(session_path) or "."
    base_name = os.path.basename(session_path)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{base_name}.",
        suffix=".tmp",
        dir=parent_dir,
    )
    fd_closed = False
    try:
        if os.name == "posix":
            try:
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                else:
                    os.chmod(tmp_path, 0o600)
            except OSError as e:
                print(f"[!] 警告：无法将 {session_path} 权限收紧为 0600: {e}")

        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd_closed = True
            json.dump(data, f)

        os.replace(tmp_path, session_path)
    except Exception:
        if not fd_closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_cookies() -> dict | None:
    """读取缓存 Cookie；未过期返回 dict，否则返回 None。"""
    if not SESSION_FILE.exists():
        return None
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data.get("ts", 0) < SESSION_TTL:
            return data["cookies"]
    except Exception:
        pass
    return None


def _is_waf_challenge(html: str | None) -> bool:
    """判断页面正文是否为教务系统 WAF 浏览器校验页。"""
    return bool(html) and (
        "location.replace(location.href.split" in html
        or "flashcookie.swf" in html
    )


def _is_cacheable_main_page_html(html: str | None) -> bool:
    """仅在页面不含 WAF/登录页特征且包含周次信息时允许复用为主页 HTML 缓存。"""
    if not html or _is_waf_challenge(html):
        return False
    if "欢迎登录" in html or "请先登录" in html or "RANDOMCODE" in html:
        return False
    return bool(re.search(r"第([一二三四五六七八九十]+|\d+)周", html))


def _close_session(sess):
    """安全关闭会话对象，兼容未实现 close() 的测试替身。"""
    close = getattr(sess, "close", None)
    if callable(close):
        close()


def _validate_cookies_with_html(cookies: dict, session=None) -> tuple[bool, str | None]:
    """用轻量请求验证 Cookie 是否仍有效，并返回 (是否有效, 可复用的主页 HTML 或 None)。"""
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        r = sess.get(MAIN_PAGE, timeout=8, allow_redirects=True)
        r.encoding = r.apparent_encoding or "utf-8"
        # 避免将返回的登录页面或 WAF 质询页误判为有效主页
        if _is_waf_challenge(r.text) or "欢迎登录" in r.text or "请先登录" in r.text or "RANDOMCODE" in r.text:
            return False, None
        is_valid = "xsMainV" in r.url and ("第" in r.text or "退出" in r.text or "xsMain" in r.text or "首页" in r.text)
        if not is_valid:
            return False, None
        cached_html = r.text if _is_cacheable_main_page_html(r.text) else None
        return True, cached_html
    except Exception:
        return False, None
    finally:
        if owns_session:
            _close_session(sess)


def validate_cookies(cookies: dict, session=None) -> bool:
    """用轻量请求验证 Cookie 是否仍有效（返回主页不是登录页则有效）。"""
    is_valid, _ = _validate_cookies_with_html(cookies, session=session)
    return is_valid


def login_and_get_cookies(username, password, headless=False, wait_login=60):
    """浏览器兜底登录占位函数，由具体引擎入口脚本实现。"""
    raise NotImplementedError("login_and_get_cookies 必须由具体浏览器引擎入口脚本提供")


# ============================================================================
# 三、会话管理与直连登录
# ============================================================================

def _login_by_requests_with_html(username, password) -> tuple[dict, str | None]:
    """尝试通过 requests 直接登录 (CAS + SSO)，成功则返回 (Cookie 字典, 可复用的主页 HTML 或 None)。"""
    import base64
    from Crypto.PublicKey import RSA
    from Crypto.Cipher import PKCS1_v1_5

    s = WafSession()
    try:
        s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        })

        # 1. 请求 CAS 登录页，建立 Session，获取 execution token
        url = "https://mycas.hut.edu.cn/cas/login?service=http%3A%2F%2Fjwxt.hut.edu.cn%2Fjsxsd%2Fsso.jsp"
        r1 = s.get(url, timeout=15)
        r1.raise_for_status()

        soup1 = BeautifulSoup(r1.text, "html.parser")
        exec_el = soup1.find("input", {"name": "execution"})
        if not exec_el:
            raise ValueError("未能解析到 CAS 登录 execution 参数")
        execution = exec_el.get("value")

        # 2. 获取 RSA 加密公钥
        r_pk = s.get("https://mycas.hut.edu.cn/cas/jwt/publicKey", timeout=10)
        r_pk.raise_for_status()
        pk_pem = r_pk.text

        # 3. 对密码进行 RSA 加密
        key = RSA.importKey(pk_pem)
        cipher = PKCS1_v1_5.new(key)
        encrypted_bytes = cipher.encrypt(password.encode("utf-8"))
        enc_pwd = "__RSA__" + base64.b64encode(encrypted_bytes).decode("utf-8")

        # 4. POST 登录请求
        data = {
            "username": username,
            "password": enc_pwd,
            "mfaState": "",
            "failN": "0",
            "execution": execution,
            "_eventId": "submit",
            "geolocation": "",
            "fpVisitorId": "",
            "submit": "Login1"
        }

        headers = {
            "Referer": url,
            "Origin": "https://mycas.hut.edu.cn"
        }
        r2 = s.post(url, data=data, headers=headers, timeout=20)
        r2.raise_for_status()

        # 5. 验证是否成功登录教务系统 (通过轻量请求验证，走 WafSession 自动重试)
        r_main = s.get(MAIN_PAGE, timeout=15)
        r_main.encoding = r_main.apparent_encoding or "utf-8"

        if _is_waf_challenge(r_main.text):
            raise RuntimeError("教务系统返回 WAF 验证页，直连登录验证失败")
        if "欢迎登录" in r_main.text or "请先登录" in r_main.text or "RANDOMCODE" in r_main.text:
            raise RuntimeError("密码错误或登录失败（返回了登录页面）")

        if "xsMainV" in r_main.url or "第" in r_main.text or "xsMain" in r_main.text or "首页" in r_main.text:
            cookies_dict = s.cookies.get_dict()
            if cookies_dict:
                cached_html = r_main.text if _is_cacheable_main_page_html(r_main.text) else None
                return cookies_dict, cached_html

        raise RuntimeError("密码错误或登录失败（未包含教务系统主页特征）")
    finally:
        _close_session(s)


def login_by_requests(username, password) -> dict:
    """尝试通过 requests 直接登录 (CAS + SSO)，成功则返回 Cookie 字典。"""
    cookies, _ = _login_by_requests_with_html(username, password)
    return cookies


_MISSING_CREDENTIALS_MSG = (
    "[!] 缺少登录凭据（学号或密码为空），且当前终端不支持交互式输入。\n"
    "    请通过以下任一方式提供凭据后重试：\n"
    "      1. 命令行参数：--user <学号> --pwd <密码>\n"
    "      2. 环境变量：设置 HUT_USERNAME 和 HUT_PASSWORD"
)

_EMPTY_INPUT_CREDENTIALS_MSG = (
    "[!] 学号或密码不能为空，已取消登录。\n"
    "    也可通过 --user/--pwd 参数或环境变量 HUT_USERNAME、HUT_PASSWORD 提供凭据。"
)


def _resolve_credentials(cli_user: str = "", cli_pwd: str = "") -> tuple[str, str]:
    """按优先级解析凭据：命令行参数 > 环境变量 HUT_USERNAME/HUT_PASSWORD > 模块常量。"""
    username = (
        (cli_user or "").strip()
        or os.environ.get("HUT_USERNAME", "").strip()
        or (USERNAME or "").strip()
    )
    password = (
        (cli_pwd or "")
        or os.environ.get("HUT_PASSWORD", "")
        or (PASSWORD or "")
    )
    return username, password


def _is_interactive_stdin() -> bool:
    """判断标准输入是否连接到交互式终端。"""
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False


def _ensure_credentials(
    username: str,
    password: str,
    *,
    _secrets_sink: list[str] | None = None,
) -> tuple[str, str]:
    """在需要执行登录前确保学号与密码非空；交互终端下提示输入，非交互下立即报错退出。"""
    username, password = _resolve_credentials(username, password)
    if _secrets_sink is not None and password:
        _secrets_sink.append(password)
    if username and password:
        return username, password

    if _is_interactive_stdin():
        try:
            if not username:
                username = input("请输入学号/账号: ").strip()
            if not password:
                password = getpass.getpass("请输入统一身份认证密码: ")
                if _secrets_sink is not None and password:
                    _secrets_sink.append(password)
        except EOFError:
            print(_MISSING_CREDENTIALS_MSG, file=sys.stderr)
            sys.exit(2)
        if not username or not password:
            print(_EMPTY_INPUT_CREDENTIALS_MSG, file=sys.stderr)
            sys.exit(2)
        return username, password

    print(_MISSING_CREDENTIALS_MSG, file=sys.stderr)
    sys.exit(2)


def _prepare_output_path(out_arg: str) -> Path | None:
    """在登录前校验 --out 输出路径：拒绝目录路径，并自动创建缺失的父目录。"""
    if not out_arg:
        return None
    out_path = Path(out_arg)
    if out_arg.endswith(("/", "\\")) or out_path.is_dir():
        print(f"[!] --out 参数不能是目录路径，请指定输出文件路径: {out_arg}", file=sys.stderr)
        sys.exit(2)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"[!] 无法创建输出目录 {out_path.parent}: {e}", file=sys.stderr)
        sys.exit(2)
    return out_path


def _get_valid_session(
    username,
    password,
    headless=False,
    relogin=False,
    fallback_engine: str | None = None,
    *,
    _secrets_sink: list[str] | None = None,
):
    """返回 (有效 Cookie 字典, 可复用的主页 HTML 或 None, 共享 WafSession)；优先读缓存，失效则重新登录。"""
    if not relogin:
        cached = load_cookies()
        if cached:
            print("[*] 发现缓存 Cookie，验证有效性 ...")
            sess = _make_session(cached)
            is_valid, main_html = _validate_cookies_with_html(cached, session=sess)
            if is_valid:
                print("[+] 缓存 Cookie 有效，跳过登录。")
                return cached, main_html, sess
            _close_session(sess)
            print("[!] 缓存 Cookie 已失效，重新登录。")

    username, password = _ensure_credentials(
        username, password, _secrets_sink=_secrets_sink
    )

    # 优先使用 requests 登录
    try:
        print("[*] 尝试通过 requests 直接登录教务系统 ...")
        cookies, main_html = _login_by_requests_with_html(username, password)
        print("[+] requests 登录成功！")
        save_cookies(cookies)
        return cookies, main_html, _make_session(cookies)
    except Exception as e:
        engine_label = BROWSER_ENGINE_NAME if fallback_engine is None else fallback_engine
        err_detail = _sanitize_error_text(str(e), (password,)) if password else str(e)
        print(f"[!] requests 登录失败: {err_detail}。将使用 {engine_label} 兜底登录 ...")

    cookies = login_and_get_cookies(username, password, headless=headless)
    return cookies, None, _make_session(cookies)


def get_valid_cookies(username, password, headless=False, relogin=False) -> dict:
    """返回有效 Cookie 字典；优先读缓存，失效则重新登录。"""
    cookies, _, sess = _get_valid_session(
        username, password, headless=headless, relogin=relogin
    )
    _close_session(sess)
    return cookies


def _waf_request(self, method, url, *args, **kwargs):
    max_retries = 3
    for i in range(max_retries):
        r = requests.Session.request(self, method, url, *args, **kwargs)
        r.encoding = r.apparent_encoding or "utf-8"
        if _is_waf_challenge(r.text):
            print(f"[*] 检测到 WAF 验证防护，正在尝试第 {i+1} 次自动绕过重试: {url}")
            time.sleep(1.2)
            continue
        return r
    return r


def _build_waf_session_class(base_cls, namespace: dict | None = None):
    req_fn = _rebind_function(_waf_request, namespace) if namespace is not None else _waf_request
    return type(
        "WafSession",
        (base_cls,),
        {
            "__doc__": "自定义 Session 类，自动拦截并重试 WAF 浏览器 Cookie 验证页。",
            "__module__": namespace.get("__name__", __name__) if namespace is not None else __name__,
            "request": req_fn,
        },
    )


WafSession = _build_waf_session_class(requests.Session if requests is not None else object)


def _make_session(cookies: dict) -> "WafSession":
    """构造带 Cookie 的 requests Session。"""
    sess = WafSession()
    sess.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": JWXT_BASE + "/",
    })
    for k, v in cookies.items():
        sess.cookies.set(k, v, domain="jwxt.hut.edu.cn")
    return sess


# ============================================================================
# 四、开学日期推算
# ============================================================================

def fetch_semester_info(cookies: dict, term: str, main_page_html: str | None = None, session=None) -> dict:
    """
    推算开学日期（第1周周一）。

    原理：
      1. 从主页正文提取当前周次（如"第13周"）
      2. 算出本周周一日期
      3. 开学日期 = 本周周一 - (当前周次-1)*7天
    同时返回总周次范围（qszc~jszc）。
    """
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        # 拿当前周次（主页正文含"第N周"）
        if not _is_cacheable_main_page_html(main_page_html):
            r = sess.get(MAIN_PAGE, timeout=10)
            r.encoding = r.apparent_encoding or "utf-8"
            html_text = r.text
        else:
            html_text = main_page_html
        m = re.search(r"第([一二三四五六七八九十]+|\d+)周", html_text)
        current_week = None
        if m:
            raw = m.group(1)
            current_week = _CN_NUM.get(raw) or (int(raw) if raw.isdigit() else None)

        # 拿起止周
        r2 = sess.get(WEEK_API, params={"xnxq01id": term}, timeout=8)
        r2.encoding = "utf-8"
        try:
            wdata = r2.json()
            start_wk = wdata[0].get("qszc", 1) if wdata else 1
            end_wk   = wdata[0].get("jszc", 18) if wdata else 18
        except Exception:
            start_wk, end_wk = 1, 18
    finally:
        if owns_session:
            _close_session(sess)

    # 推算开学日期
    semester_start = None
    if current_week:
        today = datetime.now().date()
        # 本周周一 = 今天 - weekday 偏移（weekday(): 周一=0, 周日=6）
        this_monday = today - timedelta(days=today.weekday())
        semester_start = this_monday - timedelta(weeks=current_week - 1)

    return {
        "学期": term,
        "当前周次": current_week,
        "起始周": start_wk,
        "结束周": end_wk,
        "总周数": end_wk - start_wk + 1,
        "开学日期": semester_start.strftime("%Y-%m-%d") if semester_start else None,
        "推算方法": "本周周一(%s) - (第%s周-1)*7天" % (
            (datetime.now().date() - timedelta(days=datetime.now().date().weekday())).strftime("%Y-%m-%d"),
            current_week
        ) if current_week else "未能获取当前周次",
    }


# ============================================================================
# 五、课表抓取与解析
# ============================================================================

def fetch_schedule_html(cookies, term=None, week=None, kbjcmsid=None, session=None):
    term = TERM if term is None else term
    week = WEEK if week is None else week
    kbjcmsid = KBJCMSID if kbjcmsid is None else kbjcmsid
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        params = {"viweType": "0", "xnxq01id": term, "zc": week}
        if kbjcmsid:
            params["kbjcmsid"] = kbjcmsid
        resp = sess.get(KB_API, params=params, timeout=20)
        resp.encoding = resp.apparent_encoding or "utf-8"
        if "courselists" not in resp.text and "qz-weeklyTable" not in resp.text:
            raise RuntimeError("未获取到课表数据，可能会话已失效。返回片段：\n" + resp.text[:300])
        return resp.text
    finally:
        if owns_session:
            _close_session(sess)


_LABELS = ["老师", "时间", "地点", "课程编号", "班级", "总人数", "考核方式", "总学时", "分组名", "网课群号"]
_NEXT   = r"(?=(?:" + "|".join(_LABELS) + r")[:：]|[;；]|$)"


def _field(text, label):
    m = re.search(label + r"[:：](.*?)" + _NEXT, text)
    return m.group(1).strip() if m else ""


_WEEK_SEGMENT_RE = re.compile(
    r"(?P<nums>\d+(?:[-,]\d+)*)"
    r"(?:"
    r"周(?:\((?P<p1>[单双])周?\)|(?P<p2>[单双]))?"
    r"|\((?P<p3>[单双])?周\)"
    r"|\((?P<p4>[单双])\)"
    r"|(?P<p5>[单双])周"
    r")"
)


def _parse_weeks(time_str):
    if not time_str:
        return ""
    cleaned = re.sub(r"\s+", "", time_str)
    cleaned = re.sub(r"[\[［][^\]］]*节[\]］]", "", cleaned)
    cleaned = cleaned.replace("（", "(").replace("）", ")").replace("，", ",")
    segments = []
    for m in _WEEK_SEGMENT_RE.finditer(cleaned):
        nums = m.group("nums")
        parity = m.group("p1") or m.group("p2") or m.group("p3") or m.group("p4") or m.group("p5")
        segments.append(f"{nums}({parity})" if parity else nums)
    return ",".join(segments)


def _parse_detail(text):
    text = re.sub(r"\s+", "", text)
    teacher  = _field(text, "老师")
    time_str = _field(text, "时间")
    weeks = _parse_weeks(time_str)
    jc_match = re.search(r"[\[［]([\d,\-，]+)节[\]］]", time_str) if time_str else None
    jc    = jc_match.group(1).replace("，", ",") if jc_match else ""
    place = _field(text, "地点")
    return {
        "教师": teacher, "周次": weeks, "节次": jc, "地点": place,
        "课程编号": _field(text, "课程编号"),
        "班级":     _field(text, "班级"),
        "总人数":   _field(text, "总人数"),
        "考核方式": _field(text, "考核方式"),
        "总学时":   _field(text, "总学时"),
    }


def _match_section(label: str, section_idx: int) -> dict:
    """根据首列大节标签匹配 SECTIONS；优先按中文/阿拉伯数字编号映射，仅无编号标签按行序回退。"""
    for sec in SECTIONS:
        if sec["name"] in label:
            return sec
    m_num = re.search(r"第\s*(\d+)\s*大节", label)
    if m_num:
        num = int(m_num.group(1))
        if 1 <= num <= len(SECTIONS):
            return SECTIONS[num - 1]
        return {"name": "", "jc": "", "time": ""}
    m_cn = re.search(r"第\s*([一二三四五六七八九十]+)\s*大节", label)
    if m_cn:
        num = _CN_NUM.get(m_cn.group(1))
        if num is not None and 1 <= num <= len(SECTIONS):
            return SECTIONS[num - 1]
        return {"name": "", "jc": "", "time": ""}
    return SECTIONS[section_idx] if section_idx < len(SECTIONS) else {"name": "", "jc": "", "time": ""}


def parse_schedule(html):
    soup  = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.qz-weeklyTable")
    courses, remarks = [], []
    if table:
        section_idx = 0
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 2:
                continue
            label = tds[0].get_text(strip=True)
            if "大节" not in label:
                continue
            sec = _match_section(label, section_idx)
            for col, td in enumerate(tds[1:8]):
                for li in td.select("li.courselists-item"):
                    title_el  = li.select_one(".qz-hasCourse-title")
                    detail_el = li.select_one("p.qz-hasCourse-detaillists")
                    name = title_el.get_text(strip=True) if title_el else ""
                    if not name:
                        continue
                    d = _parse_detail(detail_el.get_text(" ", strip=True) if detail_el else "")
                    courses.append({
                        "课程名":  name,
                        "星期":    WEEKDAYS[col] if col < 7 else "?",
                        "星期序号": col + 1,
                        "大节":    sec["name"],
                        "节次":    d["节次"] or sec["jc"],
                        "上课时间": sec["time"],
                        "周次":    d["周次"],
                        "教师":    d["教师"],
                        "地点":    d["地点"],
                        "班级":    d["班级"],
                        "课程编号": d["课程编号"],
                        "考核方式": d["考核方式"],
                        "总学时":  d["总学时"],
                        "总人数":  d["总人数"],
                    })
            section_idx += 1

        for tr in table.find_all("tr"):
            if tr.get_text(strip=True).startswith("备注"):
                tds = tr.find_all("td")
                if len(tds) >= 2:
                    for seg in re.split(r"[;；]", tds[1].get_text(" ", strip=True)):
                        if seg.strip():
                            remarks.append(seg.strip())
    return courses, remarks


def _section_sort_key(course: dict) -> tuple:
    """按星期序号与起止节次数值排序，无法解析时回退到末尾并按原始节次与课程名稳定排序。"""
    raw_jc = "" if course.get("节次") is None else str(course.get("节次"))
    nums = [int(x) for x in re.findall(r"\d+", raw_jc)]
    if nums:
        start_jc, end_jc = nums[0], nums[-1]
    else:
        start_jc, end_jc = 999, 999
    course_name = "" if course.get("课程名") is None else str(course.get("课程名"))
    return (course.get("星期序号", 999), start_jc, end_jc, raw_jc, course_name)


_TERM_RE = re.compile(r"^[0-9]{4}-[0-9]{4}-[0-9]+$")


def _resolve_debug_html_path(name_prefix: str, raw_term) -> Path:
    """构造并校验调试 HTML 文件路径，确保文件严格落在当前工作目录的 scratch/ 内。"""
    raw_term_str = "" if raw_term is None else str(raw_term).strip()
    safe_term = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_term_str).strip("_") or "all"

    expected_scratch = Path.cwd().resolve() / "scratch"
    raw_scratch = Path("scratch")
    if raw_scratch.is_symlink() or (hasattr(raw_scratch, "is_junction") and raw_scratch.is_junction()):
        raise ValueError(f"不安全的调试目录（不允许符号链接）: {raw_scratch}")
    if raw_scratch.exists() and not raw_scratch.is_dir():
        raise ValueError(f"不安全的调试目录（非目录）: {raw_scratch}")

    scratch_dir = raw_scratch.resolve()
    if scratch_dir != expected_scratch:
        raise ValueError(f"不安全的调试目录路径: {scratch_dir}")

    candidate = scratch_dir / f"debug_{name_prefix}_{safe_term}_page1.html"
    if candidate.is_symlink():
        raise ValueError(f"不安全的调试输出路径（不允许符号链接）: {candidate}")
    debug_path = candidate.resolve()
    if debug_path.parent != expected_scratch:
        raise ValueError(f"不安全的调试输出路径: {debug_path}")

    scratch_dir.mkdir(parents=True, exist_ok=True)
    return debug_path


def _parse_and_validate_page_response(resp, page: int) -> dict:
    """校验分页接口单页 HTTP 状态与 JSON 业务结构，异常时立即抛出 RuntimeError。"""
    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"第 {page} 页 HTTP 请求失败，状态码: {status_code}")

    try:
        js = resp.json()
    except Exception as exc:
        status_part = f"，状态码: {status_code}" if status_code is not None else ""
        raise RuntimeError(f"第 {page} 页响应 JSON 解析失败{status_part}: {type(exc).__name__}") from exc

    if not isinstance(js, dict):
        status_part = f"，状态码: {status_code}" if status_code is not None else ""
        raise RuntimeError(f"第 {page} 页接口响应格式异常（非 JSON 对象）{status_part}: {type(js).__name__}")

    code = js.get("code")
    data = js.get("data")
    invalid_fields = []
    if isinstance(code, bool) or code != 0:
        invalid_fields.append("code")
    if not isinstance(data, list):
        invalid_fields.append("data")
    if invalid_fields:
        status_part = f"HTTP={status_code}, " if status_code is not None else ""
        code_summary = (
            repr(code) if isinstance(code, (int, float, str, bool)) or code is None else type(code).__name__
        )
        raise RuntimeError(
            f"第 {page} 页接口业务状态异常 ({status_part}code={code_summary}, 出错字段: {', '.join(invalid_fields)})"
        )

    return js


def _parse_total_count(js: dict, page: int = 1, status_code=None) -> int:
    """严格解析分页接口返回的 count 字段，缺失或非合法非负整数时抛出 RuntimeError。"""
    status_part = f"HTTP={status_code}, " if status_code is not None else ""
    code = js.get("code")
    code_summary = (
        repr(code) if isinstance(code, (int, float, str, bool)) or code is None else type(code).__name__
    )

    if "count" not in js:
        raise RuntimeError(
            f"第 {page} 页接口响应缺少总条数字段 ({status_part}code={code_summary}, 出错字段: count)"
        )

    raw_count = js["count"]
    if isinstance(raw_count, bool):
        raise RuntimeError(
            f"第 {page} 页接口总条数字段非法 ({status_part}code={code_summary}, 出错字段: count, 类型: bool)"
        )
    if isinstance(raw_count, int):
        total_count = raw_count
    elif isinstance(raw_count, str):
        try:
            total_count = int(raw_count.strip())
        except ValueError as exc:
            raise RuntimeError(
                f"第 {page} 页接口总条数字段非合法整数 ({status_part}code={code_summary}, 出错字段: count)"
            ) from exc
    else:
        raise RuntimeError(
            f"第 {page} 页接口总条数字段非合法整数 ({status_part}code={code_summary}, 出错字段: count, 类型: {type(raw_count).__name__})"
        )

    if total_count < 0:
        raise RuntimeError(
            f"第 {page} 页接口总条数字段不能为负数 ({status_part}code={code_summary}, 出错字段: count)"
        )
    return total_count


def _fetch_all_pages(sess, url: str, base_payload: dict, method: str = "GET", debug: bool = False) -> list:
    """
    通用分页拉取所有数据。
    """
    page_size = 20
    payload = base_payload.copy()
    payload["pageNum"] = "1"
    payload["pageSize"] = str(page_size)

    all_items = []

    print(f"[*] 正在请求第 1 页: {url} 参数: {payload}")
    if method == "GET":
        r = sess.get(url, params=payload, timeout=20)
    else:
        r = sess.post(url, data=payload, timeout=20)

    r.encoding = r.apparent_encoding or "utf-8"

    # 仅在显式开启 --debug 时保存第一页调试内容，避免默认落盘学生明文成绩与考场信息
    if debug:
        try:
            name_prefix = "exam" if "xsksap_list" in url else "grade"
            debug_path = _resolve_debug_html_path(
                name_prefix, payload.get("xnxqid") or payload.get("kksj")
            )
            with open(debug_path, "w", encoding="utf-8") as f:
                f.write(r.text)
        except Exception:
            pass

    js = _parse_and_validate_page_response(r, page=1)
    data_list = js["data"]
    total_count = _parse_total_count(js, page=1, status_code=getattr(r, "status_code", None))
    all_items.extend(data_list)

    print(f"[+] 第 1 页获取成功，返回 {len(data_list)} 条，总共 {total_count} 条记录")

    if total_count > 0 and not data_list:
        raise RuntimeError(f"第 1 页返回空列表，但预期共 {total_count} 条记录")

    if total_count > page_size:
        total_pages = math.ceil(total_count / page_size)
        print(f"[*] 检测到多页数据，共 {total_pages} 页，开始拉取后续页面...")
        for page in range(2, total_pages + 1):
            page_payload = payload.copy()
            page_payload["pageNum"] = str(page)
            print(f"[*] 正在请求第 {page}/{total_pages} 页: {url} 参数: {page_payload}")
            if method == "GET":
                r_page = sess.get(url, params=page_payload, timeout=20)
            else:
                r_page = sess.post(url, data=page_payload, timeout=20)
            r_page.encoding = r_page.apparent_encoding or "utf-8"
            js_page = _parse_and_validate_page_response(r_page, page=page)
            page_data = js_page["data"]
            if not page_data:
                raise RuntimeError(
                    f"第 {page}/{total_pages} 页返回空列表，已获取 {len(all_items)} 条，预期共 {total_count} 条"
                )
            all_items.extend(page_data)
            print(f"[+] 第 {page} 页获取成功，当前追加 {len(page_data)} 条记录")

    if len(all_items) != total_count:
        raise RuntimeError(
            f"分页数据不完整：已获取 {len(all_items)} 条，预期共 {total_count} 条"
        )

    return all_items


def fetch_server_terms(cookies: dict, session=None) -> tuple:
    """
    访问课表页面，从下拉框中解析当前活动学期和所有可选学期。
    返回: (当前学期, [所有学期列表])
    """
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        r = sess.get(KB_API, params={"viweType": "0"}, timeout=20)
        r.encoding = r.apparent_encoding or "utf-8"
        soup = BeautifulSoup(r.text, "html.parser")
        select_el = soup.find("select", id="xnxq01id")
        if select_el:
            options = select_el.find_all("option")
            all_terms = []
            current_term = None
            for opt in options:
                raw_val = opt.get("value")
                val = raw_val.strip() if isinstance(raw_val, str) else ""
                if val and _TERM_RE.fullmatch(val):
                    all_terms.append(val)
                    if opt.has_attr("selected") or "selected" in opt.attrs:
                        current_term = val

            if not current_term and all_terms:
                current_term = all_terms[0]

            if current_term:
                return current_term, all_terms
            if options:
                print(
                    f"[!] 教务系统学期下拉框包含 {len(options)} 个选项，但均未通过格式校验，将回退至本地推算学期"
                )
    except Exception as e:
        print(f"[!] 从教务系统解析学期列表失败: {e}")
    finally:
        if owns_session:
            _close_session(sess)

    # 兜底计算
    fallback_term = _get_default_term()
    return fallback_term, [fallback_term]


# ============================================================================
# 六、考试安排抓取与解析
# ============================================================================

def fetch_exams(cookies: dict, term: str, session=None, debug: bool = False) -> list:
    """
    接口: GET /jsxsd/xsks/xsksap_list
    """
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        # 1. 访问查询页面以建立会话参数上下文
        print("[*] 正在请求考试安排表单上下文...")
        query_frm_url = JWXT_BASE + "/xsks/xsksap_query"
        try:
            sess.get(query_frm_url, timeout=15)
        except Exception as e:
            print(f"[!] 获取考试表单上下文失败: {e}")

        url = JWXT_BASE + "/xsks/xsksap_list"
        payload = {
            "xnxqid": term,
            "xqlb": ""
        }

        print(f"[*] 正在请求考试安排 JSON 接口 (通过分页 helper): {url} 参数: {payload}")
        raw_data = _fetch_all_pages(sess, url, payload, method="GET", debug=debug)

        # 将 JSON 键映射为前端显示所需的标准中文表头名
        field_map = {
            "xqmc": "校区",
            "ksxq": "考试校区",
            "kssj": "考试时间",
            "js_mc": "考场",
            "kch": "课程编号",
            "kskcmc": "课程名称",
            "jsxm": "授课教师",
            "zwh": "座位号",
            "zkzh": "准考证号",
            "ksccmc": "考试场次",
            "bzywmc": "备注"
        }

        exams = []
        for item in raw_data:
            row = {}
            for json_key, ch_name in field_map.items():
                val = item.get(json_key)
                row[ch_name] = str(val).strip() if val is not None else ""
            exams.append(row)
        print(f"[+] 考试安排拉取成功，共获得 {len(exams)} 条考试安排记录。")
        return exams
    finally:
        if owns_session:
            _close_session(sess)


# ============================================================================
# 七、成绩查询抓取与解析
# ============================================================================

def fetch_grades(cookies: dict, term: str, session=None, debug: bool = False) -> list:
    """
    接口: GET /jsxsd/kscj/cjcx_list
    """
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        # 1. 访问成绩查询页面，设定会话上下文，以便能拉取到成绩
        print("[*] 正在请求课程成绩表单上下文...")
        frm_url = JWXT_BASE + "/kscj/cjcx_frm"
        try:
            sess.get(frm_url, timeout=15)
        except Exception as e:
            print(f"[!] 获取课程成绩表单上下文失败: {e}")

        # 2. 调用 Layui table 所需 Jun 分页接口
        url = JWXT_BASE + "/kscj/cjcx_list"
        query_term = "" if term in ("auto", "") else term
        payload = {
            "kksj": query_term,
            "kcxz": "",
            "kcsx": "",
            "kcmc": "",
            "xsfs": "all",
            "sfxsbcxq": "1"
        }

        print(f"[*] 正在请求课程成绩 API 接口 (通过分页 helper): {url} 参数: {payload}")
        raw_data = _fetch_all_pages(sess, url, payload, method="GET", debug=debug)

        # 将 JSON 键映射为前端显示所需的标准中文表头名
        field_map = {
            "xnxqid": "开课学期",
            "kch": "课程编号",
            "kc_mc": "课程名称",
            "ksdw": "开课单位",
            "zcjstr": "成绩",
            "cjbs": "成绩标识",
            "xf": "学分",
            "zxs": "总学时",
            "jd": "绩点",
            "ksfs": "考核方式",
            "ksxz": "考试性质",
            "kcsx": "课程属性",
            "kcxzmc": "课程性质",
            "bcxq": "补重学期",
            "txklb": "通选课类别"
        }

        grades = []
        for item in raw_data:
            row = {}
            for json_key, ch_name in field_map.items():
                val = item.get(json_key)
                row[ch_name] = str(val).strip() if val is not None else ""
            grades.append(row)
        print(f"[+] 成绩拉取成功，共获得 {len(grades)} 门课程成绩记录。")
        return grades
    finally:
        if owns_session:
            _close_session(sess)


def dump_menu_links(cookies: dict, session=None):
    """抓取教务系统的左侧导航菜单，提取所有链接并写入 scratch/menu_links.txt。"""
    owns_session = session is None
    sess = session or _make_session(cookies)
    try:
        # 尝试抓取左侧菜单页
        left_url = JWXT_BASE + "/framework/xsMain_left.htmlx"
        r = sess.get(left_url, timeout=10)
        r.encoding = r.apparent_encoding or "utf-8"

        soup = BeautifulSoup(r.text, "html.parser")
        links = []
        for a in soup.find_all("a"):
            href = a.get("href", "").strip()
            text = a.get_text(strip=True)
            if href and text:
                links.append(f"{text}: {href}")

        # 如果左侧菜单没有链接，尝试抓取主页
        if not links:
            main_url = JWXT_BASE + "/framework/xsMainV.htmlx"
            r_main = sess.get(main_url, timeout=10)
            r_main.encoding = r_main.apparent_encoding or "utf-8"
            soup_main = BeautifulSoup(r_main.text, "html.parser")
            for frame in soup_main.find_all("frame"):
                src = frame.get("src", "").strip()
                name = frame.get("name", "").strip()
                if src:
                    links.append(f"Frame {name}: {src}")

        os.makedirs("scratch", exist_ok=True)
        with open("scratch/menu_links.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(links))
        print("[+] 已成功导出导航菜单链接至 scratch/menu_links.txt")
    except Exception as e:
        print(f"[!] 导出导航菜单失败: {e}")
    finally:
        if owns_session:
            _close_session(sess)


# ============================================================================
# 八、主入口
# ============================================================================

class _SilentArgumentParser(argparse.ArgumentParser):
    """不向 stderr 输出也不直接 sys.exit 的 ArgumentParser，用于异常回退解析。"""
    def error(self, message):
        raise ValueError(message)

    def exit(self, status=0, message=None):
        raise ValueError(message or "")


def _build_arg_parser(
    description: str | None = None,
    *,
    add_help: bool = True,
    parser_cls=argparse.ArgumentParser,
) -> argparse.ArgumentParser:
    ap = parser_cls(
        description=CLI_DESCRIPTION if description is None else description,
        add_help=add_help,
    )
    ap.add_argument("--user",    default="",       help="学号（也支持环境变量 HUT_USERNAME）")
    ap.add_argument("--pwd",     default="",       help="统一身份认证密码（也支持环境变量 HUT_PASSWORD）")
    ap.add_argument("--term",    default=TERM,     help="学年学期，如 2025-2026-2")
    ap.add_argument("--week",    default=WEEK,     help="周次，留空=整学期")
    ap.add_argument("--kbjcmsid",default=KBJCMSID, help="节次时间模式 id，留空走默认")
    ap.add_argument("--headless",action="store_true", help="无头模式")
    ap.add_argument("--relogin", action="store_true", help="强制重新登录，忽略缓存 Cookie")
    ap.add_argument("--dump-menu", action="store_true", help="导出教务导航菜单链接至 scratch/menu_links.txt")
    ap.add_argument("--mode",    default="all",
                    choices=["schedule", "exam", "grade", "info", "all"],
                    help="抓取模式：schedule(课表) / exam(考试) / grade(成绩) / info(学期信息) / all（默认）")
    ap.add_argument("--out",     default="", help="结果输出 JSON 文件；留空只打印不存盘")
    ap.add_argument("--debug",   action="store_true", help="保存分页接口第一页原始响应到 scratch/ 供调试，并在出错时输出完整堆栈")
    return ap


def main(description: str | None = None, *, _cli_ctx: dict | None = None):
    ap = _build_arg_parser(description=description)
    args = ap.parse_args()

    secrets_sink = None
    if _cli_ctx is not None:
        _cli_ctx["parsed"] = True
        _cli_ctx["debug"] = bool(args.debug)
        _cli_ctx["pwd"] = args.pwd or ""
        secrets_sink = _cli_ctx["secrets"]
        if args.pwd:
            secrets_sink.append(args.pwd)

    out_path = _prepare_output_path(args.out)
    _ensure_base_dependencies()

    username, password = _resolve_credentials(args.user, args.pwd)
    if secrets_sink is not None and password:
        secrets_sink.append(password)

    # ---- 获取有效 Cookie 与共享会话 ----
    cookies, main_page_html, sess = _get_valid_session(
        username,
        password,
        headless=args.headless,
        relogin=args.relogin,
        _secrets_sink=secrets_sink,
    )
    try:
        # 仅在 --term 留空或为 auto 时从教务系统解析当前学期
        target_term = args.term
        if not target_term or target_term == "auto":
            server_current_term, server_all_terms = fetch_server_terms(
                cookies, session=sess
            )
            print(f"[+] 教务系统当前学期: {server_current_term}, 可选学期: {server_all_terms}")
            target_term = server_current_term

        # 按需导出菜单链接以供调试
        if args.dump_menu:
            dump_menu_links(cookies, session=sess)

        result = {}

        # ---- 学期信息 / 开学日期 ----
        if args.mode in ("info", "all"):
            info = fetch_semester_info(cookies, target_term, main_page_html=main_page_html, session=sess)
            result["学期信息"] = info
            print("\n========== 学期信息 ==========")
            for k, v in info.items():
                print("  %s: %s" % (k, v))

        # ---- 课表 ----
        if args.mode in ("schedule", "all"):
            html = fetch_schedule_html(
                cookies, term=target_term, week=args.week, kbjcmsid=args.kbjcmsid, session=sess
            )
            courses, remarks = parse_schedule(html)
            courses_sorted = sorted(courses, key=_section_sort_key)
            result["学期"]   = target_term
            result["课程"]   = courses_sorted
            result["备注"]   = remarks

            # 顺便获取学期信息（含开学日期）以自动推算开学时间
            if "学期信息" not in result:
                try:
                    info = fetch_semester_info(cookies, target_term, main_page_html=main_page_html, session=sess)
                    result["学期信息"] = info
                except Exception as e:
                    print("[!] 自动获取学期信息失败:", e)

            print("\n========== 课表（%s，共 %d 门次） ==========" % (target_term, len(courses)))

            for c in courses_sorted:
                print("  {星期} {大节}({节次}节) {上课时间} | {课程名} | {教师} | 第{周次}周 | {地点}".format(**c))
            if remarks:
                print("\n---- 备注/实践类课程 ----")
                for r in remarks:
                    print("  *", r)

        # ---- 考试安排 ----
        if args.mode in ("exam", "all"):
            exams = fetch_exams(cookies, target_term, session=sess, debug=args.debug)
            result["考试安排"] = exams
            print("\n========== 考试安排（%d 场） ==========" % len(exams))
            for e in exams:
                print("  ", " | ".join(str(v) for v in e.values() if v))

        # ---- 成绩 ----
        if args.mode in ("grade", "all"):
            grades = fetch_grades(cookies, args.term, session=sess, debug=args.debug)
            result["成绩"] = grades
            print("\n========== 课程成绩（%d 条） ==========" % len(grades))
            for g in grades:
                print("  ", " | ".join(str(v) for v in g.values() if v))

        # ---- 落盘 ----
        if out_path is not None:
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            print("\n[+] 已保存到 %s" % args.out)
    finally:
        _close_session(sess)


def _parse_cli_fallback(args_list: list[str]) -> tuple[bool, str]:
    """复用 _build_arg_parser 解析 --debug 与 --pwd，确保与 argparse 语义一致。"""
    ap = _build_arg_parser(add_help=False, parser_cls=_SilentArgumentParser)
    try:
        ns, _ = ap.parse_known_args(args_list)
        return bool(ns.debug), (ns.pwd or "")
    except ValueError:
        fallback_ap = _SilentArgumentParser(add_help=False)
        fallback_ap.add_argument("--pwd", default="")
        fallback_ap.add_argument("--debug", action="store_true")
        try:
            ns, _ = fallback_ap.parse_known_args(args_list)
            return bool(ns.debug), (ns.pwd or "")
        except ValueError:
            return False, ""


def _collect_secrets(
    args_list: list[str] | None = None,
    *,
    extra_secrets=(),
    parsed_pwd: str | None = None,
) -> tuple[str, ...]:
    """收集不应出现在错误输出中的敏感值（含已解析凭据、交互输入密码、环境变量与模块常量）。"""
    candidates = [
        os.environ.get("HUT_PASSWORD", ""),
        PASSWORD or "",
    ]
    if parsed_pwd is not None:
        if parsed_pwd:
            candidates.append(parsed_pwd)
    elif args_list:
        _, fallback_pwd = _parse_cli_fallback(args_list)
        if fallback_pwd:
            candidates.append(fallback_pwd)
    for secret in extra_secrets:
        if secret:
            candidates.append(str(secret))
    unique = {val for val in candidates if val}
    return tuple(sorted(unique, key=len, reverse=True))


def _sanitize_error_text(text: str, secrets: tuple[str, ...]) -> str:
    """对错误摘要或堆栈文本中的敏感凭据做脱敏替换。"""
    sanitized = text
    for secret in secrets:
        sanitized = sanitized.replace(secret, "***")
    return sanitized


def _call_main_with_ctx(cli_ctx: dict) -> None:
    try:
        sig = inspect.signature(main)
        accepts_ctx = "_cli_ctx" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_ctx = False
    if accepts_ctx:
        main(_cli_ctx=cli_ctx)
    else:
        main()


def _run_cli(argv: list[str] | None = None) -> None:
    """顶层 CLI 入口：默认输出简洁错误摘要，仅在指定 --debug 时打印完整堆栈。"""
    args_list = sys.argv[1:] if argv is None else list(argv)
    cli_ctx = {"parsed": False, "debug": False, "pwd": "", "secrets": []}
    try:
        if argv is None:
            _call_main_with_ctx(cli_ctx)
        else:
            old_argv = sys.argv
            sys.argv = [old_argv[0] if old_argv else "hut_schedule.py", *args_list]
            try:
                _call_main_with_ctx(cli_ctx)
            finally:
                sys.argv = old_argv
    except KeyboardInterrupt:
        sys.exit(1)
    except Exception as exc:
        if cli_ctx["parsed"]:
            debug_enabled = bool(cli_ctx["debug"])
            secrets = _collect_secrets(
                extra_secrets=cli_ctx["secrets"],
                parsed_pwd=cli_ctx["pwd"],
            )
        else:
            debug_enabled, fallback_pwd = _parse_cli_fallback(args_list)
            secrets = _collect_secrets(
                extra_secrets=cli_ctx["secrets"],
                parsed_pwd=fallback_pwd,
            )
        if debug_enabled:
            tb_text = _sanitize_error_text(traceback.format_exc(), secrets)
            print(tb_text, file=sys.stderr, end="")
        else:
            err_text = _sanitize_error_text(str(exc), secrets) or exc.__class__.__name__
            print(f"[!] 运行失败 ({exc.__class__.__name__}): {err_text}", file=sys.stderr)
            print("    如需查看完整堆栈信息，请添加 --debug 参数重试。", file=sys.stderr)
        sys.exit(1)


# ============================================================================
# 九、入口模块命名空间绑定辅助
# ============================================================================

_SHARED_FUNCTIONS = (
    _get_default_term,
    _ensure_base_dependencies,
    save_cookies,
    load_cookies,
    _is_waf_challenge,
    _is_cacheable_main_page_html,
    _close_session,
    _validate_cookies_with_html,
    validate_cookies,
    _login_by_requests_with_html,
    login_by_requests,
    _resolve_credentials,
    _is_interactive_stdin,
    _ensure_credentials,
    _prepare_output_path,
    _get_valid_session,
    get_valid_cookies,
    _make_session,
    fetch_semester_info,
    fetch_schedule_html,
    _field,
    _parse_weeks,
    _parse_detail,
    _match_section,
    parse_schedule,
    _section_sort_key,
    _resolve_debug_html_path,
    _parse_and_validate_page_response,
    _parse_total_count,
    _fetch_all_pages,
    fetch_server_terms,
    fetch_exams,
    fetch_grades,
    dump_menu_links,
    _build_arg_parser,
    main,
    _parse_cli_fallback,
    _collect_secrets,
    _sanitize_error_text,
    _call_main_with_ctx,
    _run_cli,
)


def _rebind_function(fn, namespace: dict):
    """将共享函数绑定到目标入口模块的全局命名空间，确保模块级 monkeypatch 彼此隔离。"""
    bound = types.FunctionType(
        fn.__code__,
        namespace,
        name=fn.__name__,
        argdefs=fn.__defaults__,
        closure=fn.__closure__,
    )
    bound.__kwdefaults__ = fn.__kwdefaults__
    bound.__doc__ = fn.__doc__
    bound.__annotations__ = dict(fn.__annotations__)
    bound.__module__ = namespace.get("__name__", fn.__module__)
    return bound


def bind_entrypoint(
    namespace: dict,
    *,
    fallback_engine: str,
    cli_description: str,
    auto_install_deps: bool = False,
):
    """向引擎入口模块注入共享符号，并将共享类与函数绑定到该模块自身的全局命名空间。"""
    namespace.update({
        "re": re,
        "sys": sys,
        "os": os,
        "json": json,
        "getpass": getpass,
        "inspect": inspect,
        "tempfile": tempfile,
        "time": time,
        "argparse": argparse,
        "math": math,
        "traceback": traceback,
        "datetime": datetime,
        "timedelta": timedelta,
        "Path": Path,
        "requests": requests,
        "BeautifulSoup": BeautifulSoup,
        "USERNAME": USERNAME,
        "PASSWORD": PASSWORD,
        "TERM": TERM,
        "WEEK": WEEK,
        "KBJCMSID": KBJCMSID,
        "CAS_LOGIN": CAS_LOGIN,
        "SSO_ENTRY": SSO_ENTRY,
        "JWXT_BASE": JWXT_BASE,
        "KB_API": KB_API,
        "EXAM_API": EXAM_API,
        "GRADE_API": GRADE_API,
        "MAIN_PAGE": MAIN_PAGE,
        "WEEK_API": WEEK_API,
        "SESSION_FILE": SESSION_FILE,
        "SESSION_TTL": SESSION_TTL,
        "WEEKDAYS": list(WEEKDAYS),
        "SECTIONS": [dict(sec) for sec in SECTIONS],
        "_CN_NUM": dict(_CN_NUM),
        "_LABELS": list(_LABELS),
        "_NEXT": _NEXT,
        "_WEEK_SEGMENT_RE": _WEEK_SEGMENT_RE,
        "_TERM_RE": _TERM_RE,
        "_MISSING_CREDENTIALS_MSG": _MISSING_CREDENTIALS_MSG,
        "_EMPTY_INPUT_CREDENTIALS_MSG": _EMPTY_INPUT_CREDENTIALS_MSG,
        "_SilentArgumentParser": _SilentArgumentParser,
        "_build_waf_session_class": _build_waf_session_class,
        "BROWSER_ENGINE_NAME": fallback_engine,
        "CLI_DESCRIPTION": cli_description,
        "AUTO_INSTALL_BASE_DEPS": auto_install_deps,
    })

    waf_base = requests.Session if requests is not None else object
    namespace["WafSession"] = _build_waf_session_class(waf_base, namespace)

    for fn in _SHARED_FUNCTIONS:
        namespace[fn.__name__] = _rebind_function(fn, namespace)
