"""What AgentPath can see and safely say about a page: a text description with
a reference per element, plain facts about one element, and a fingerprint."""
import hashlib
import re

INTERACTIVE = {"button", "link", "menuitem", "tab", "checkbox", "radio", "option", "switch", "textbox",
               "searchbox", "combobox", "menuitemcheckbox", "menuitemradio", "treeitem"}
_LINE = re.compile(r'^\s*- \'?(?P<role>[a-z]+)(?: "(?P<name>(?:\\.|[^"\\])*)")?(?P<rest>.*)$')
_VALUE_ROLES = ("textbox", "searchbox", "combobox", "spinbutton", "slider")

FACTS_JS = """e => {
  const up = f => { for (let n = e; n; n = n.parentElement) if (f(n)) return n; return null; };
  const land = up(n => n.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true],nav,[role=navigation],main,[role=main],header,[role=banner],aside,footer,[role=menu]'));
  const a = e.closest('a[href]');
  return { region: land ? (land.getAttribute('role') || land.tagName.toLowerCase()) : 'page',
    overlay: !!up(n => n.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]') || getComputedStyle(n).position === 'fixed'),
    submits: !!(e.form && (e.type === 'submit' || e.type === 'image')),
    href: a ? a.href : '', same_site: a ? a.origin === location.origin || !/^https?:/.test(a.protocol) : true,
    script_link: a ? !/^https?:$/.test(a.protocol) : false,
    label: [e.id, e.title, e.getAttribute('aria-label'), e.innerText].filter(Boolean).join(' ') };
}"""


class View:
    """One observation of a page."""

    def __init__(self, page, scrub):
        self.page = page
        lines, self.elements, field = [], {}, None
        for line in page.aria_snapshot(mode="ai").splitlines():
            m, depth = _LINE.match(line), len(line) - len(line.lstrip())
            if field is not None and depth > field:
                if line.lstrip().startswith("- text:"):
                    continue                                 # the typed value, when the field also has a placeholder
            else:
                field = depth if m and m["role"] in _VALUE_ROLES else None
            if m and m["role"] in _VALUE_ROLES:
                line = re.sub(r'(\[ref=\w+\].*?):\s.*$', r"\1", line)    # what was typed is never part of the description
            ref = re.search(r"\[ref=(\w+)\]", line)
            if m and ref and m["role"] in INTERACTIVE and m["name"]:
                name = re.sub(r'\\(.)', r"\1", m["name"].replace("''", "'") if line.lstrip().startswith("- '") else m["name"])
                self.elements[ref[1]] = {"role": m["role"], "name": name, "disabled": "[disabled]" in m["rest"]}
            lines.append(line)
        self.text = scrub("\n".join(lines))
        ident = page.url + "|" + "|".join(f"{e['role']}:{e['name']}:{e['disabled']}" for e in self.elements.values())
        self.fingerprint = hashlib.sha256(ident.encode()).hexdigest()[:16]

    def selector(self, ref: str) -> dict | None:
        """The recorded-style selector for exactly this element, or None if it cannot be pinned down."""
        e = self.elements.get(ref)
        if not e:
            return None
        want = self.page.locator(f"aria-ref={ref}").element_handle(timeout=2000)
        if want.owner_frame() != self.page.main_frame:       # inside a frame: not healed
            return None
        found = self.page.get_by_role(e["role"], name=e["name"], exact=True)
        same = [i for i in range(min(found.count(), 50)) if found.nth(i).evaluate("(a, b) => a === b", want)]
        if len(same) != 1:
            return None
        sel = {"kind": "role", "role": e["role"], "name": e["name"], "exact": True}
        return {**sel, "nth": same[0]} if found.count() > 1 else sel


def facts(locator) -> dict:
    return locator.evaluate(FACTS_JS, timeout=2000)
