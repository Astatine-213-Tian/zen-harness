# Navigation

Know when the next page is really there, or failed to load: after clicks that navigate, reloads, SPA route changes.

## Waiting after a click

`goto_url(url)` returns once the new document is interactive. After a click, `press_key("Enter")` or `js("location.href = ...")` that navigates, call `wait_for_load()`. It waits for the **new** page: the daemon watches each tab's navigation events and gives an action 300 ms to start a navigation before treating the page as staying put. `wait_for_element(...)` works the same way, so it won't match an element on the page you're leaving.

```python
click("#next")
wait_for_load()
print(page_info()["url"])
```

## When a page does not load

`goto_url`, `new_tab` and `wait_for_load()` raise `NavigationFailed` when the page fails to load: connection refused, unknown host, bad certificate, a redirect to a dead address. The message names the page and Firefox's error; `e.url` and `e.error` hold them.

```python
try:
    new_tab("https://intranet.example/")
except NavigationFailed as e:
    print(e.error)                  # NS_ERROR_UNKNOWN_HOST
```

- The tab stays controlled, on Zen's error page or on `about:blank`. Send it somewhere else with `goto_url(...)`, or `close_tab()`.
- An HTTP error (404, 500) is still a page, so nothing is raised. Check the title or the content.
- `NS_BINDING_ABORTED` from `goto_url` means the load was stopped, not broken: the server answered without a page (HTTP 204), or something else navigated the tab first. The tab stays where it was. After a click, `wait_for_load()` returns `True` in that case.
- If the message says Zen was updated while it was running, no new page will load until Zen restarts (`NS_ERROR_DOCUMENT_LOAD_LISTENER_NO_PARENT_CHANNEL`, tab left on `about:blank`). Don't retry: ask the user to restart Zen. `zen-harness doctor` prints the same line.

## Reload

```python
bidi("browsingContext.reload", context=current_tab()["targetId"], wait="complete")
```

Reloading keeps form state (a ticked checkbox stays ticked); use `goto_url(...)` for a clean page.

## Single-page apps

`history.pushState` route changes fire no load at all; `page_info()["url"]` changes at once. Wait for the content: `wait_for_element(...)` or `wait_for_network_idle()` (see `zen-harness notes network`).

## Dialogs during navigation

If a page shows `alert()` while loading, the navigation returns with the dialog open, and `wait_for_load()` raises `DialogOpen` until it is answered:

```python
goto_url("https://example.com/")
info = page_info()
if "dialog" in info:
    print(info["dialog"])           # {'type': 'alert', 'message': ...}
    handle_dialog()
wait_for_load()
```

Leaving a page with unsaved changes never opens the "Leave page?" prompt from `goto_url`: it waits for the page to save, then raises `UnsavedChanges` (pass `leave=True` to discard).

More in `zen-harness notes dialogs`.
