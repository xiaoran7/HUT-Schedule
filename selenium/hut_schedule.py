# -*- coding: utf-8 -*-
"""
湖南工业大学 教务系统爬虫
==========================

功能：
  1. 个人课表 (--mode schedule)
  2. 考试安排 (--mode exam)
  3. 课程成绩 (--mode grade)
  4. 学期信息 (--mode info)      —— 含开学日期推算
  5. 全部数据 (--mode all)       —— 默认（课表+考试+成绩+学期信息）

关键接口（抓包确认）：
  登录   : https://mycas.hut.edu.cn/cas/login  (CAS SPA)
  SSO    : http://jwxt.hut.edu.cn/jsxsd/sso.jsp
  课表   : GET /jsxsd/xskb/xskb_list.do?viweType=0&xnxq01id=<学期>&zc=<周次>
  考试   : GET /jsxsd/xsksap/xsksap_list.do?xnxq01id=<学期>
  成绩   : POST /jsxsd/kscj/cjcx_list.do  body: oper=&kch=&kcmc=&xnxq01id=<学期>
  周次   : GET /jsxsd/xskb/jxzlzc_xnxq_ajax?xnxq01id=<学期>
  当前周 : GET /jsxsd/framework/xsMainV.htmlx  (正文含"第N周")

Cookie 持久化：
  保存到 ~/.hut_session.json（含过期时间戳），下次优先复用，失效才重新 Selenium 登录。

依赖：
  pip install requests beautifulsoup4 selenium webdriver-manager

用法：
  python hut_schedule.py                         # 全部（默认：课表+考试+成绩+学期信息，等同 --mode all）
  python hut_schedule.py --mode schedule         # 个人课表
  python hut_schedule.py --mode exam             # 考试安排
  python hut_schedule.py --mode grade            # 课程成绩
  python hut_schedule.py --mode info             # 学期信息（含开学日期）
  python hut_schedule.py --mode all              # 全部（默认：课表+考试+成绩+学期信息）
  python hut_schedule.py --term 2025-2026-2 --out result.json
  python hut_schedule.py --relogin               # 强制重新登录，忽略缓存 Cookie
"""

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import hut_schedule_core

hut_schedule_core.bind_entrypoint(
    globals(),
    fallback_engine="Selenium",
    cli_description="湖南工业大学教务爬虫",
)


# ============================================================================
# 二、Selenium 登录
# ============================================================================

def login_and_get_cookies(username, password, headless=False, wait_login=60):
    """驱动 Chrome 完成 CAS 登录，返回 Cookie 字典。"""
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    options = Options()
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--start-maximized")

    try:
        driver = webdriver.Chrome(options=options)
    except Exception:
        from selenium.webdriver.chrome.service import Service
        from webdriver_manager.chrome import ChromeDriverManager
        driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)

    try:
        print("[*] 打开统一身份认证登录页 ...")
        driver.get(CAS_LOGIN)

        try:
            WebDriverWait(driver, 20).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "input[type='password']:not([type='hidden'])")
                )
            )
            # 找可见账号框
            user_input = None
            for sel in [
                "input[type='text']:not([type='hidden'])",
                "input[type='tel']",
                "input[autocomplete='username']",
                "input[placeholder*='账号']",
                "input[placeholder*='学号']",
            ]:
                els = [e for e in driver.find_elements(By.CSS_SELECTOR, sel) if e.is_displayed()]
                if els:
                    user_input = els[0]
                    break
            pwd_input = next(
                (e for e in driver.find_elements(By.CSS_SELECTOR, "input[type='password']")
                 if e.is_displayed()), None
            )

            if user_input and pwd_input:
                # 用 NativeInputEvent 触发 Vue v-model 响应式更新
                def fill(el, val):
                    driver.execute_script(
                        "var el=arguments[0],val=arguments[1],"
                        "nv=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value');"
                        "nv.set.call(el,val);"
                        "el.dispatchEvent(new Event('input',{bubbles:true}));"
                        "el.dispatchEvent(new Event('change',{bubbles:true}));"
                        "el.dispatchEvent(new KeyboardEvent('keyup',{bubbles:true}));",
                        el, val
                    )
                fill(user_input, username)
                time.sleep(0.3)
                fill(pwd_input, password)
                time.sleep(0.5)
                pwd_input.send_keys(Keys.RETURN)
                print("[*] 已填入账号密码并按回车提交")
        except Exception as e:
            print("[!] 自动填写未完成，请在弹出的浏览器中手动登录：", e)

        print("[*] 等待登录成功（最多 %d 秒）..." % wait_login)
        deadline = time.time() + wait_login
        logged_in = False
        while time.time() < deadline:
            url = driver.current_url
            names = {c["name"] for c in driver.get_cookies()}
            src = driver.page_source
            if "CASTGC" in names or "TGC" in names or "/cas/login" not in url or "登录成功" in src:
                logged_in = True
                break
            time.sleep(1.5)
        if not logged_in:
            raise TimeoutError("登录超时（%d秒），请检查账号密码或手动完成验证。" % wait_login)

        # 单点登录进教务系统
        print("[*] 通过 sso.jsp 单点登录进入教务系统 ...")
        driver.get(SSO_ENTRY)
        WebDriverWait(driver, 20).until(
            lambda d: "jsxsd" in d.current_url or "jwxt" in d.current_url
        )
        driver.get(KB_API)
        time.sleep(1.5)

        cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
        print("[+] 登录成功，已获取 %d 个 Cookie。" % len(cookies))
        save_cookies(cookies)
        return cookies
    finally:
        driver.quit()


if __name__ == "__main__":
    _run_cli()
