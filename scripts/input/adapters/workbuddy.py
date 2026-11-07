"""WorkBuddy desktop adapter (CDP; selectors are config/probe driven)."""

import pathlib
import time

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "workbuddy"
    display_name = "WorkBuddy"
    default_process_names = ("WorkBuddy.exe", "workbuddy.exe")
    default_title_regex = "WorkBuddy"

    # WorkBuddy's Slate composer can get into a state where the DOM holds the
    # injected text but React never enables the send button (observed after a
    # few failed injections). A reload restores a clean composer; the workspace
    # selection survives in its SQLite DB.
    def _body(self):
        from .. import cdp
        port = self.cdp_port()
        title = str(self.spec.input.get("cdp_title_regex") or "")
        url = str(self.spec.input.get("cdp_url_regex") or "")
        target = cdp.find_target(port, title, url)
        if target is None:
            return ""
        conn = cdp._CDP(target["webSocketDebuggerUrl"])
        try:
            return conn.evaluate("document.body.innerText") or ""
        finally:
            conn.close()

    def _click(self, texts):
        from .. import cdp
        port = self.cdp_port()
        title = str(self.spec.input.get("cdp_title_regex") or "")
        url = str(self.spec.input.get("cdp_url_regex") or "")
        return cdp.click_texts(port, list(texts), title, url)

    def _ensure_clean_composer(self, ctx):
        body = self._body()
        if "选择工作空间" in body:
            self._click(["选择工作空间"])
            time.sleep(1.2)
            name = pathlib.Path(str(ctx.working_directory or "")).name
            if name:
                self._click([name])
                time.sleep(2.0)
        self._click(["新建任务"])
        time.sleep(1.5)

    def _composer_stuck(self):
        from .. import cdp
        port = self.cdp_port()
        title = str(self.spec.input.get("cdp_title_regex") or "")
        url = str(self.spec.input.get("cdp_url_regex") or "")
        target = cdp.find_target(port, title, url)
        if target is None:
            return False
        conn = cdp._CDP(target["webSocketDebuggerUrl"])
        try:
            state = conn.evaluate("""(() => {
              const ed=[...document.querySelectorAll('[contenteditable="true"]')]
                .find(e=>e.offsetWidth||e.offsetHeight);
              const send=document.querySelector('.cr-input-toolbar__send');
              const btn=send? send.querySelector('button'):null;
              return {len: ed ? (ed.innerText||'').trim().length : 0,
                      disabled: btn ? btn.disabled : false};
            })()""")
        finally:
            conn.close()
        return bool(state and state["len"] > 5 and state["disabled"])

    def _reload(self):
        from .. import cdp
        port = self.cdp_port()
        title = str(self.spec.input.get("cdp_title_regex") or "")
        url = str(self.spec.input.get("cdp_url_regex") or "")
        target = cdp.find_target(port, title, url)
        if target is None:
            return
        conn = cdp._CDP(target["webSocketDebuggerUrl"])
        try:
            conn.evaluate("location.reload()")
        finally:
            conn.close()
        time.sleep(10.0)

    def _dispatch_cdp(self, ctx):
        from ..contract import DispatchState
        self._ensure_clean_composer(ctx)
        result = super()._dispatch_cdp(ctx)
        if result.state == DispatchState.SENT and self._composer_stuck():
            self._reload()
            self._ensure_clean_composer(ctx)
            result = super()._dispatch_cdp(ctx)
        return result
