"""The menu shown at the top of every page, so one address reaches everything."""
from __future__ import annotations

ITEMS = (("/monitor", "Report"), ("/monitor/guide", "Guide"), ("/fast", "Sync"),
         ("/backfill", "History"), ("/accounts", "Accounts"))


def with_menu(page: str, current: str, body_padding: int = 0) -> str:
    """`page` with the menu as the first thing in its body. `body_padding` is the
    page's own padding in px, undone so the menu reaches the screen edges."""
    pad = body_padding
    links = "".join(
        f'<a href="{path}"{" aria-current=page" if path == current else ""}>{name}</a>'
        for path, name in ITEMS)
    menu = f"""<style>
#menu{{display:flex;justify-content:center;background:#10263f;margin:-{pad}px -{pad}px {pad}px;padding:0 4px;
 font:600 15px/1.2 Archivo,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
#menu a{{flex:1 1 0;max-width:130px;display:flex;align-items:center;justify-content:center;min-height:50px;
 color:#fff;text-decoration:none;border-bottom:4px solid transparent;border-top:4px solid transparent}}
#menu a:hover{{text-decoration:underline;text-underline-offset:4px}}
#menu a[aria-current]{{color:#ffd02b;border-bottom-color:#ffd02b}}
#menu a:focus-visible{{outline:3px solid #ffd02b;outline-offset:-3px}}
@media(max-width:400px){{#menu{{font-size:14px}}}}
</style><div id="menu" role="navigation" aria-label="Pages">{links}</div>"""
    return page.replace("<body>", "<body>" + menu, 1)
