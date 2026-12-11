"""The page settle module: knows when a tab is settled (see GLOSSARY.md).

The daemon feeds it every navigation cause, every browsingContext event and the network events
of navigation requests; helpers ask it to wait. State is per tab: a navigation cause or dialog
in a frame belongs to the tab that holds the frame, while navigations of a frame alone don't
move the tab. Zen reports each context's parent in contextCreated, and replays that event for
every existing tab and frame when a session subscribes, so the frame tree needs no lookups.

It also knows when a tab's navigation failed to load. Zen says so in the fetchError of the
navigation's own request, at once; its navigationFailed event only comes when the tab's next
navigation starts, and not at all when an error page is shown.
"""
import threading
import time

GRACE = 0.3  # seconds a navigation cause gets to show up as a navigation

_NAVIGATION_DONE = ("browsingContext.load", "browsingContext.navigationFailed",
                    "browsingContext.fragmentNavigated", "browsingContext.downloadWillBegin")
# The navigation has its document (or became a download), so it won't fail to load any more.
_NAVIGATION_ANSWERED = ("browsingContext.load", "browsingContext.downloadWillBegin")
# A navigation request that ends with one of these was stopped, not failed: the server sent
# no page (HTTP 204), the page called window.stop(), or another navigation replaced it.
_STOPPED = "NS_BINDING_"


class PageSettle:
    def __init__(self, document_ready=lambda tab: True, clock=time.monotonic):
        """document_ready(tab) -> bool: whether the tab's document finished loading, for tabs
        whose load happened before this module saw it. It is called without the lock held."""
        self.document_ready = document_ready
        self.clock = clock
        self.cond = threading.Condition()
        self.parent = {}  # context -> parent context; None for a tab
        self.navigating = {}  # tab -> [navigation id, committed?] of its started, unfinished navigation
        self.latest = {}  # tab -> id of its last started navigation, finished or not
        self.answered = {}  # tab -> id of its last navigation, once that has a document or download
        self.failed = {}  # tab -> {navigation, url, error} of its last navigation, if the load failed
        self.last_cause = {}  # tab -> time of its last navigation cause
        self.last_nav = {}  # tab -> time its last navigation started
        self.dialogs = {}  # tab -> {type, message, defaultValue} of its open dialog

    def tab_of(self, ctx):
        with self.cond:
            return self._tab(ctx)

    def cause(self, ctx):
        """Record a navigation cause aimed at ctx (a tab or a frame in it)."""
        with self.cond:
            self.last_cause[self._tab(ctx)] = self.clock()

    def dialog(self, ctx):
        """The dialog open in ctx's tab, or None."""
        with self.cond:
            return self.dialogs.get(self._tab(ctx))

    def event(self, method, p):
        """Feed one browsingContext event. Returns the tab it concerns."""
        ctx = p.get("context")
        with self.cond:
            if method == "browsingContext.contextCreated":
                self.parent[ctx] = p.get("parent")
            tab = self._tab(ctx)
            is_tab = self.parent.get(ctx) is None
            nav = p.get("navigation")
            if method.startswith("network."):
                if is_tab and nav is not None and nav == self.latest.get(tab):
                    self._navigation_request(method, p, tab, nav)
            elif method == "browsingContext.navigationStarted" and is_tab:
                # One navigation at a time per tab: a new one supersedes (aborts) the last.
                self.navigating[tab] = [nav, False]
                self.last_nav[tab] = self.clock()
                self.latest[tab] = nav
                self.answered.pop(tab, None)
                self.failed.pop(tab, None)
            elif method == "browsingContext.navigationCommitted" and is_tab:
                if self.navigating.get(tab, [None])[0] == nav:
                    self.navigating[tab][1] = True  # the new document is in place
            elif method in _NAVIGATION_DONE and is_tab:
                if nav is None or self.navigating.get(tab, [None])[0] == nav:
                    self.navigating.pop(tab, None)
                if method in _NAVIGATION_ANSWERED and nav is not None and nav == self.latest.get(tab):
                    self.answered[tab] = nav
            elif method == "browsingContext.userPromptOpened":
                self.dialogs[tab] = {k: p.get(k) for k in ("type", "message", "defaultValue")}
            elif method == "browsingContext.userPromptClosed":
                self.dialogs.pop(tab, None)
                if p.get("type") == "beforeunload" and not p.get("accepted"):
                    self.navigating.pop(tab, None)  # stayed on the page
            elif method == "browsingContext.contextDestroyed":
                gone = {c for c in self.parent if self._descends(c, ctx)} | {ctx}
                for c in gone:
                    self.parent.pop(c, None)
                if is_tab:
                    for d in (self.navigating, self.last_cause, self.last_nav, self.dialogs,
                              self.latest, self.answered, self.failed):
                        d.pop(ctx, None)
            self.cond.notify_all()
            return tab

    def _navigation_request(self, method, p, tab, nav):
        """A network event of the request that loads the document of the tab's last navigation."""
        if method == "network.responseCompleted":
            if not 300 <= (p.get("response", {}).get("status") or 0) < 400:  # a redirect goes on
                self.answered[tab] = nav
                self.failed.pop(tab, None)  # Zen retried a failed request, and got the page
            return
        if method != "network.fetchError":
            return
        error = p.get("errorText") or "unknown error"
        if not error.startswith(_STOPPED):
            self.failed[tab] = {"navigation": nav, "url": p.get("request", {}).get("url"), "error": error}
        # No load event will end this navigation. Another navigation may follow at once (the one
        # that replaced it, or Zen's retry over http), so it gets the grace period to start.
        if self.navigating.get(tab, [None])[0] == nav:
            self.navigating.pop(tab)
        self.last_cause[tab] = self.clock()
        self.last_nav.pop(tab, None)

    def failure(self, ctx, navigation, timeout=0.0):
        """Why navigation `navigation` of ctx's tab failed to load: {navigation, url, error},
        or None if it didn't. Waits up to `timeout` while that is not known yet: the navigation
        is the tab's last one, and has neither a document nor an error."""
        end = self.clock() + timeout
        with self.cond:
            tab = self._tab(ctx)
            while True:
                failed = self.failed.get(tab)
                if failed and failed["navigation"] == navigation:
                    return failed
                now = self.clock()
                if self.latest.get(tab) != navigation or self.answered.get(tab) == navigation or now >= end:
                    return None
                self.cond.wait(end - now)

    def wait(self, ctx, need_load, timeout):
        """Wait until ctx's tab is settled: its new document in place, or with need_load also
        loaded. Returns {"state": "settled" | "failed" | "dialog" | "timeout", "dialog": ...};
        "failed" is a settled tab whose last navigation failed to load, with "failure":
        {navigation, url, error}. timeout=0 only checks."""
        end = self.clock() + timeout
        while True:
            with self.cond:
                tab = self._tab(ctx)
                while True:
                    now = self.clock()
                    state, wake = self._check(tab, need_load, now)
                    if state == "dialog":
                        return {"state": "dialog", "dialog": self.dialogs[tab]}
                    if state == "settled" and tab in self.failed:  # nothing more will load
                        return {"state": "failed", "dialog": None, "failure": self.failed[tab]}
                    if state == "settled":
                        break
                    if now >= end:
                        return {"state": "timeout", "dialog": None}
                    self.cond.wait(min(end, wake or end) - now)
            if not need_load or self.document_ready(tab):
                return {"state": "settled", "dialog": None}
            if self.clock() >= end:
                return {"state": "timeout", "dialog": None}
            with self.cond:  # its load event may still come; poll in case it came before we looked
                self.cond.wait(min(0.05, end - self.clock()))

    def _check(self, tab, need_load, now):
        if tab in self.dialogs:
            return "dialog", None
        nav = self.navigating.get(tab)
        if nav and (need_load or not nav[1]):
            return "pending", None  # an event will end it
        cause, started = self.last_cause.get(tab), self.last_nav.get(tab)
        if cause is None or (started is not None and started >= cause) or now - cause >= GRACE:
            return "settled", None
        return "pending", cause + GRACE

    def _tab(self, ctx):
        seen = set()
        while self.parent.get(ctx) is not None and ctx not in seen:
            seen.add(ctx)
            ctx = self.parent[ctx]
        return ctx

    def _descends(self, ctx, ancestor):
        seen = set()
        while (ctx := self.parent.get(ctx)) is not None and ctx not in seen:
            if ctx == ancestor:
                return True
            seen.add(ctx)
        return False
