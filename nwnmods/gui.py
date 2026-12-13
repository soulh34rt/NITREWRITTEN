"""Graphical user interface for NITREWRITTEN — tkinter-based mod manager."""

import base64
import io
import re
import shutil
import sys
import tempfile
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

try:  # tkinter is only needed for the GUI; the CLI must work without it (headless servers)
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:  # pragma: no cover - depends on the Python build
    tk = filedialog = messagebox = simpledialog = ttk = None

from . import config as _config
from ._common import (AUTHOR, Err, REPO_URL, STATE_COLORS, STATE_LABELS, STATE_SYMBOLS,
                      SYS, VERSION, conflict_partners, mod_state, skipped_report)
from .detection import (Game, classify, detect_all, launch, launch_preferred,
                        open_path, select_game)
from .erf import hak_conflicts, inspect_module, module_requirements
from .files import CONTENT_DIRS, download, setup_7zip
from .library import Library
from .texts import normalize_language, translate
from .vault import VAULT_GAMES, _author_is_valid, vault_catalog, vault_fetch_bytes, vault_project_info
from .updates import check_updates


def _vault_fields_with_author(fields, item):
    result = dict(fields)
    if not _author_is_valid(result.get("Author")):
        result.pop("Author", None)
        author = item.get("author", "")
        if _author_is_valid(author):
            result["Author"] = author
    return result


def _localized_filetypes(filetypes, language):
    return [(translate(label, language), pattern) for label, pattern in filetypes]


def _sort_treeview(tree, column, descending=False):
    def sort_key(item):
        value = tree.set(item, column)
        try:
            return 0, float(value)
        except (TypeError, ValueError):
            return 1, str(value).casefold()

    items = sorted(tree.get_children(""), key=sort_key, reverse=descending)
    for index, item in enumerate(items):
        tree.move(item, "", index)
    tree.heading(column, command=lambda: _sort_treeview(tree, column, not descending))


def load_cfg():
    return _config.load_cfg()


def save_cfg(c):
    return _config.save_cfg(c)

_splash_shown = False


def _show_splash(root, cfg):
    """Show the startup splash as a Toplevel over `root`; returns it or None.

    The window closes itself after cfg['splash_ms'] milliseconds (<=0 = no
    auto-close is treated as "no splash"). Never raises: a broken image or
    display problem must not block the app.
    """
    global _splash_shown
    if _splash_shown or not cfg.get("splash_enabled"):
        return None
    ms = int(cfg.get("splash_ms", 2000) or 2000)
    if ms <= 0:
        return None
    img_path = cfg.get("splash_image") or ""
    if not img_path:
        return None
    p = Path(img_path)
    if not p.exists():
        return None
    try:
        from PIL import Image, ImageTk
        root.withdraw()
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        img = Image.open(p)
        img.thumbnail((1024, 768))
        photo = ImageTk.PhotoImage(img)
        lbl = tk.Label(win, image=photo, bd=0)
        lbl.image = photo
        lbl.pack()
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w, h = win.winfo_width(), win.winfo_height()
        win.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")
        win.after(ms, lambda: (win.destroy(), root.deiconify()))
        _splash_shown = True
        return win
    except Exception:  # noqa: BLE001
        try:
            root.deiconify()
        except Exception:  # noqa: BLE001
            pass
        return None


MOD_FILETYPES = [("Mods & Packages", "*.zip *.7z *.rar *.tar *.gz *.bz2 *.xz *.hak *.tlk *.mod *.erf *.nwm"),
                 ("All Files", "*.*")]


def _ask_conflict(policy, conf, language="en"):
    """Conflict policy shared by the advanced GUI and the basic mode window."""
    if policy in ("overwrite", "skip"):
        return policy
    lines = "\n".join(f"\u2022 {r}  \u2190  {o}" for r, o in conf[:12])
    more = translate("\n\u2026 and {count} more", language, count=len(conf) - 12) if len(conf) > 12 else ""
    r = messagebox.askyesnocancel(
        translate("File Conflicts", language),
        translate("{count} file(s) already exist:\n\n{lines}{more}\n\nYes = Overwrite (with backup)\nNo = Skip them\nCancel = Abort installation",
                  language, count=len(conf), lines=lines, more=more))
    return "overwrite" if r else ("skip" if r is False else "cancel")


def apply_profile_safe(lib, name, on_conflict=None):
    """Apply a profile; returns None on success or the error message (e.g. profile not found)."""
    try:
        lib.apply_profile(name, on_conflict)
    except Err as e:
        return str(e)
    return None


def guard_success(guard, fn, *args):
    """Return whether a guarded operation completed, including operations returning None."""
    success = object()

    def run():
        fn(*args)
        return success

    return guard(run) is success


def basic_install(paths, cfg, on_conflict=None, games=None):
    """Install `paths` into the preferred installation without needing the full GUI.

    Returns a list of (path, installed_name, error, skipped): `error` is None on success, and
    `installed_name` is None when it failed; `skipped` lists the files that already existed and
    were not overwritten. Raises Err if no installation is available.
    """
    games = games if games is not None else detect_all(cfg)
    game = select_game(games, cfg)
    if game is None:
        raise Err("No NWN installation found. Open the advanced mode and use 'Add...' to locate your game folder.")
    ip = cfg.get("installations", {}).get(str(game.root), {})
    lower = ip.get("lowercase", cfg.get("lowercase", True))
    policy = ip.get("policy", cfg.get("policy", "ask"))
    lib = Library(game.user)
    results = []
    for p in paths:
        try:
            language = normalize_language(cfg.get("language", "en"))
            n = lib.install(p, None, lower,
                            on_conflict or (lambda conf: _ask_conflict(policy, conf, language)))
            results.append((p, n, None, list(lib.last_skipped)))
        except Err as e:
            results.append((p, None, str(e), list(lib.last_skipped)))
    return results


def run_gui(initial_user=None):
    if tk is None:
        raise SystemExit("The graphical interface requires tkinter (Linux: install python3-tk). "
                         "The command-line interface works without it.")

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("NITREWRITTEN - NWN Mod Manager")
            self.geometry("1100x850")
            self.minsize(900, 700)
            
            # Load assets
            if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
                self.res = Path(sys._MEIPASS) / "resources"
            else:
                self.res = Path(__file__).resolve().parent.parent / "resources"
            try:
                if (self.res / "pluma.ico").exists():
                    try:
                        from PIL import Image, ImageTk
                        icon_img = Image.open(self.res / "pluma.ico")
                        self.icon_photo = ImageTk.PhotoImage(icon_img)
                        self.iconphoto(True, self.icon_photo)
                        if SYS == "Windows":
                            self.iconbitmap(str(self.res / "pluma.ico"))
                    except Exception:
                        if SYS == "Windows":
                            self.iconbitmap(str(self.res / "pluma.ico"))
            except Exception:
                pass
            
            self.cfg = load_cfg()
            self.language = normalize_language(self.cfg.get("language", "en"))
            self.selected_language = self.language
            self._language_restart_notified = False
            self.title(self._tr("NITREWRITTEN - NWN Mod Manager"))
            self.games, self.game, self.lib = [], None, None
            self.vault_items, self.vault_info, self.vault_sel = [], {}, None
            self.vault_shown, self.vault_busy, self.vault_sort, self._img = [], False, ("posted", True), None
            self.vault_incomplete = False
            self.v_dark = tk.BooleanVar(value=self.cfg.get("dark_mode", False))
            self.v_lower = tk.BooleanVar(value=self.cfg["lowercase"])
            self.v_convert_bik = tk.BooleanVar(value=self.cfg.get("convert_bik", True))
            self.v_policy = tk.StringVar(value=self.cfg["policy"])
            self.v_basic = tk.BooleanVar(value=_config.basic_mode_enabled(self.cfg))
            
            self._apply_theme() # Apply theme BEFORE building to set correct styles
            self._build()
            self.after(100, lambda: self.detect(initial_user))

        def _apply_theme(self):
            dark = self.v_dark.get()
            bg = "#1E1E1E" if dark else "#ffffff"
            panel = "#252526" if dark else "#f3f3f3"
            self._panel_bg = panel
            self._state_palette = STATE_COLORS["dark" if dark else "light"]
            fg = "#E0E0E0" if dark else "#000000"
            header_fg = "#4DA3FF" if dark else "#1a73e8"
            btn_bg = "#333337" if dark else "#e1e1e1"
            btn_active = "#3C3C3C" if dark else "#d0d0d0"
            tree_bg = "#252526" if dark else "#ffffff"
            tree_fg = "#E0E0E0" if dark else "#000000"
            field_bg = "#252526" if dark else "#ffffff"
            secondary_fg = "#9D9D9D" if dark else "#666666"
            border = "#3C3C3C" if dark else "#c8c8c8"
            
            style = ttk.Style()
            # In Dark Mode, we use 'clam' even on Windows because 'vista/xpnative' doesn't support custom colors well
            if dark:
                style.theme_use("clam")
            else:
                if SYS == "Windows": style.theme_use("vista")
                elif SYS == "Darwin": style.theme_use("aqua")
                else: style.theme_use("clam")
                
            style.configure("TFrame", background=panel)
            style.configure("TLabel", background=panel, foreground=fg, font=("Segoe UI", 13))
            style.configure("Secondary.TLabel", background=panel, foreground=secondary_fg, font=("Segoe UI", 11))
            style.configure("Header.TLabel", background=panel, foreground=header_fg, font=("Segoe UI", 13, "bold"))
            style.configure("TButton", background=btn_bg, foreground=fg, font=("Segoe UI", 12), padding=(8, 3))
            style.map("TButton", background=[("active", btn_active)], foreground=[("active", header_fg)])
            style.configure("Treeview", background=tree_bg, foreground=tree_fg, fieldbackground=tree_bg, font=("Segoe UI", 12), rowheight=26)
            style.configure("Treeview.Heading", background=btn_bg, foreground=fg, borderwidth=1, font=("Segoe UI", 12, "bold"), relief="flat")
            style.map("Treeview", background=[("selected", "#264F78")], foreground=[("selected", "#ffffff")])
            
            style.configure("TNotebook", background=bg, borderwidth=0)
            style.configure("TNotebook.Tab", background=btn_bg, foreground=fg, padding=[10, 4])
            style.map("TNotebook.Tab", background=[("selected", panel)], foreground=[("selected", header_fg)])
            
            style.configure("TCombobox", fieldbackground=field_bg, background=btn_bg, foreground=fg, arrowcolor=fg, bordercolor=border)
            style.map("TCombobox", fieldbackground=[("readonly", field_bg)], foreground=[("readonly", fg)])
            style.configure("TEntry", fieldbackground=field_bg, foreground=fg, insertcolor=fg, bordercolor=border)
            style.map("TEntry", fieldbackground=[("readonly", field_bg)], foreground=[("readonly", fg)])

            style.configure("TSeparator", background=border)
            style.configure("TPanedwindow", background=bg)

            style.configure("TCheckbutton", background=bg, foreground=fg)
            style.map("TCheckbutton", background=[("active", bg)], foreground=[("active", fg)])

            self.configure(background=bg)
            if hasattr(self, "banner_lbl"):
                self.banner_lbl.configure(background=bg)

            if hasattr(self, "logbox"):
                self.logbox.configure(background=tree_bg, foreground=fg,
                                      insertbackground=fg,
                                      highlightthickness=1,
                                      highlightbackground=border,
                                      borderwidth=0)
            if hasattr(self, "v_det"):
                self.v_det.configure(background=tree_bg, foreground=fg,
                                     insertbackground=fg,
                                     highlightthickness=1,
                                     highlightbackground=border,
                                     borderwidth=0)

            listbox_args = {"background": tree_bg, "foreground": tree_fg,
                            "selectbackground": header_fg, "borderwidth": 0, "highlightthickness": 1,
                            "highlightbackground": "#444" if dark else "#ccc"}
            for attr in ("lb_prof", "lb_bak", "lb_vfiles", "lb_games"):
                if hasattr(self, attr):
                    getattr(self, attr).configure(**listbox_args)

            if hasattr(self, "v_det"):
                self.v_det.tag_configure("header", foreground=header_fg, font=("Segoe UI", 12, "bold"))
                self.v_det.tag_configure("field", foreground=secondary_fg)

            if hasattr(self, "tv_mods"):
                self._config_mod_tags()
                self._update_mod_mark()
            if hasattr(self, "_legend_labels"):
                for st, lbl in self._legend_labels.items():
                    lbl.configure(fg=self._state_palette[st][0], bg=panel)
            self._det_colors = {"fg": fg, "header": header_fg, "secondary": secondary_fg, "bg": tree_bg}
            if hasattr(self, "mod_det"):
                self._config_mod_detail_tags()
                self._update_mod_detail()
            if hasattr(self, "_mod_tip") and self._mod_tip is not None:
                self._hide_mod_tooltip()

        def _tr(self, value, **values):
            return translate(value, self.language, **values)

        def _translate_widget_tree(self, widget=None):
            widget = self if widget is None else widget
            try:
                if isinstance(widget, ttk.Notebook):
                    for tab in widget.tabs():
                        current = widget.tab(tab, "text")
                        widget.tab(tab, text=self._tr(current))
                elif isinstance(widget, ttk.Treeview):
                    for column in widget["columns"]:
                        current = widget.heading(column, "text")
                        widget.heading(column, text=self._tr(current))
                else:
                    current = widget.cget("text")
                    if current:
                        widget.configure(text=self._tr(current))
            except (tk.TclError, TypeError, AttributeError):
                pass
            for child in widget.winfo_children():
                self._translate_widget_tree(child)

        # ---- construccion
        def _build(self):
            # Toolbar (28px): icon + name, installation selector, actions
            tb = ttk.Frame(self, padding=(6, 4))
            tb.pack(fill="x")
            try:
                from PIL import Image, ImageTk
                if (self.res / "pluma.ico").exists():
                    ic = Image.open(self.res / "pluma.ico")
                    ic.thumbnail((20, 20))
                    self._toolbar_icon = ImageTk.PhotoImage(ic)
                    ttk.Label(tb, image=self._toolbar_icon).pack(side="left", padx=(0, 4))
            except Exception:
                pass
            ttk.Label(tb, text="NitRewritten", font=("Segoe UI", 11, "bold")).pack(side="left", padx=(0, 10))
            ttk.Label(tb, text="NWN Installation:").pack(side="left", padx=(0, 4))
            self.combo = ttk.Combobox(tb, state="readonly")
            self.combo.pack(side="left", fill="x", expand=True, padx=4)
            self.combo.bind("<<ComboboxSelected>>", lambda e: self.set_game(self.combo.current()))
            for txt, fn in (("Scan", self.detect), ("Add...", self.add_folder),
                            ("Folder", lambda: self.game and open_path(self.game.user)),
                            ("Launch Game", self.play)):
                ttk.Button(tb, text=txt, command=fn).pack(side="left", padx=2)

            # Notebook (tabs flush to content)
            nb = ttk.Notebook(self)
            nb.pack(fill="both", expand=True, padx=6, pady=(2, 0))
            self.nb = nb
            self.tab_mods, self.tab_cont, self.tab_vault = ttk.Frame(nb), ttk.Frame(nb), ttk.Frame(nb)
            self.tab_prof, self.tab_bak = ttk.Frame(nb), ttk.Frame(nb)
            self.tab_set, self.tab_log = ttk.Frame(nb), ttk.Frame(nb)
            for t, n in ((self.tab_mods, "Mods"), (self.tab_vault, "Vault"), (self.tab_cont, "Content"), (self.tab_prof, "Profiles"),
                         (self.tab_bak, "Backups"), (self.tab_set, "Settings"), (self.tab_log, "Log")):
                nb.add(t, text=n)
            self._build_mods()
            self._build_vault()
            self._build_content()
            self._build_profiles()
            self._build_backups()
            self._build_settings()
            self.logbox = tk.Text(self.tab_log, state="disabled", wrap="word")
            self.logbox.pack(fill="both", expand=True)
            nb.bind("<<NotebookTabChanged>>", self._tab_changed)

            # Status bar (26px)
            sb = ttk.Frame(self, padding=(6, 3))
            sb.pack(fill="x", side="bottom")
            self.status_left = ttk.Label(sb, text="", style="Secondary.TLabel")
            self.status_left.pack(side="left")
            self.status_right = ttk.Label(sb, text="", style="Secondary.TLabel")
            self.status_right.pack(side="right")
            self._translate_widget_tree()

        def _btns(self, parent, items):
            f = ttk.Frame(parent)
            f.pack(fill="x", pady=(0, 6))
            for txt, fn in items:
                ttk.Button(f, text=self._tr(txt), command=fn).pack(side="left", padx=2)
            return f

        def _tree(self, parent, cols, widths):
            fr = ttk.Frame(parent)
            fr.pack(fill="both", expand=True)
            tv = ttk.Treeview(fr, columns=cols, show="headings", selectmode="extended")
            for c, w in zip(cols, widths):
                tv.heading(c, text=self._tr(c.capitalize()))
                tv.column(c, width=w, anchor="w")
            sb = ttk.Scrollbar(fr, command=tv.yview)

            def _onscroll(*a):
                sb.set(*a)
                if tv is getattr(self, "tv_mods", None):
                    self._update_mod_mark()

            tv.configure(yscrollcommand=_onscroll)
            tv.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            return tv

        # ---- mod list state colors (single source of truth: STATE_COLORS)
        def _config_mod_tags(self):
            for st, (fg_c, bg_c) in self._state_palette.items():
                self.tv_mods.tag_configure(st, foreground=fg_c, background=bg_c)
            # Selected rows keep the blue selection; the state mark shows on the left.
            self.tv_mods.tag_configure("sel", background="#264F78", foreground="#ffffff")

        def _mods_select(self, _e=None):
            tv = self.tv_mods
            sel = set(tv.selection())
            for iid in tv.get_children():
                tags = [t for t in tv.item(iid, "tags") if t != "sel"]
                if iid in sel:
                    tags.append("sel")
                if list(tv.item(iid, "tags")) != tags:
                    tv.item(iid, tags=tags)
            self._update_mod_mark()
            self._update_mod_detail()

        def _update_mod_mark(self):
            """State-color strip on the left edge of the selected mod row."""
            mark = getattr(self, "_state_mark", None)
            if mark is None:
                return
            sel = self.tv_mods.selection()
            bb = self.tv_mods.bbox(sel[0]) if sel else None
            if not bb:
                mark.place_forget()
                return
            x, y, _w, h = bb
            tags = self.tv_mods.item(sel[0], "tags")
            state = next((t for t in tags if t in STATE_LABELS), "active")
            mark.configure(bg=self._state_palette[state][0])
            mark.place(x=x, y=y, width=4, height=h)

        # ---- mod detail panel (info + conflicts, click a mod name to select it)
        def _config_mod_detail_tags(self):
            c = getattr(self, "_det_colors", None)
            if not c or not hasattr(self, "mod_det"):
                return
            det = self.mod_det
            det.configure(background=c["bg"], foreground=c["fg"], insertbackground=c["fg"])
            det.tag_configure("header", foreground=c["header"], font=("Segoe UI", 12, "bold"))
            det.tag_configure("section", foreground=c["header"], font=("Segoe UI", 11, "bold"))
            det.tag_configure("field", foreground=c["secondary"], font=("Segoe UI", 9, "bold"))
            det.tag_configure("value", foreground=c["fg"], font=("Segoe UI", 10))
            det.tag_configure("file", foreground=c["secondary"], font=("Consolas", 9))
            det.tag_configure("modlink", foreground=c["header"], underline=True,
                              font=("Segoe UI", 10, "bold"))
            det.tag_configure("toggle", foreground=c["header"], underline=True,
                              font=("Segoe UI", 9))
            for st in ("active", "disabled", "conflict"):
                fg_c, _bg_c = self._state_palette[st]
                det.tag_configure(f"state_{st}", foreground=fg_c, font=("Segoe UI", 10, "bold"))

        def _update_mod_detail(self):
            det = getattr(self, "mod_det", None)
            if det is None:
                return
            det.configure(state="normal")
            det.delete("1.0", "end")
            for t in getattr(self, "_mod_detail_tags", []):
                try:
                    det.tag_delete(t)
                except tk.TclError:
                    pass
            self._mod_detail_tags = []
            sel = self.tv_mods.selection()
            name = sel[0] if sel else None
            if not self.lib or not name or name not in self.lib.mods:
                det.insert("end", self._tr("Select a mod to see its details and conflicts."), ("value",))
                det.configure(state="disabled")
                return
            m = self.lib.mods[name]
            partners = getattr(self, "_mod_partners", {})
            conflicts = getattr(self, "_mod_conflicts", {}).get(name, {})
            state = mod_state(m["enabled"], name in partners)
            det.insert("end", f"{name}\n", "header")
            status = f"{STATE_SYMBOLS[state]} {self._tr(STATE_LABELS[state])}"
            if state == "conflict":
                status += f" ({len(partners[name])})"
            det.insert("end", f"{status}\n\n", f"state_{state}")
            for label, value in (
                ("Files", str(len(m["files"]))),
                ("Date", m["date"][:10]),
                ("Source", m["source"] if m["source"].startswith("http") else Path(m["source"]).name),
                ("Author", m.get("author") or "-"),
                ("Notes", m.get("notes") or "-"),
            ):
                det.insert("end", f"{self._tr(label)}: ", "field")
                det.insert("end", f"{value}\n", "value")
            if conflicts:
                det.insert("end", f"\n{self._tr('Conflicts')}\n", "section")
                show_all = name in self._detail_expanded
                total = 0
                for other in sorted(conflicts):
                    files = conflicts[other]
                    total += len(files)
                    tag = f"mod::{other}"
                    det.insert("end", f"{other} ", ("modlink", tag))
                    det.insert("end", f"({len(files)} shared)\n", "field")
                    det.tag_bind(tag, "<Button-1>", lambda _e, o=other: self._select_mod(o))
                    self._mod_detail_tags.append(tag)
                    shown = files if show_all else files[:10]
                    for f in shown:
                        det.insert("end", f"  {f}\n", "file")
                    if not show_all and len(files) > len(shown):
                        det.insert("end", f"  ... {len(files) - len(shown)} {self._tr('more')}\n", "field")
                if total > 10:
                    label = (self._tr("Hide extra files") if show_all
                             else self._tr("Show all files ({count})", count=total))
                    tag = "toggle::all"
                    det.insert("end", f"\n{label}\n", ("toggle", tag))
                    det.tag_bind(tag, "<Button-1>", lambda _e: self._toggle_detail_files())
                    self._mod_detail_tags.append(tag)
            else:
                note = (self._tr("Mod is disabled - disabled mods never conflict.")
                        if not m["enabled"] else self._tr("No conflicts with other active mods."))
                det.insert("end", f"\n{note}\n", "value")
            det.configure(state="disabled")

        def _detail_motion(self, event):
            """Hand cursor over clickable mod names / show-all links in the detail panel."""
            idx = self.mod_det.index(f"@{event.x},{event.y}")
            over_link = any(t.startswith("mod::") or t == "toggle::all"
                            for t in self.mod_det.tag_names(idx))
            self.mod_det.configure(cursor="hand2" if over_link else "")

        def _toggle_detail_files(self):
            sel = self.tv_mods.selection()
            if not sel:
                return
            name = sel[0]
            if name in self._detail_expanded:
                self._detail_expanded.discard(name)
            else:
                self._detail_expanded.add(name)
            self._update_mod_detail()

        def _select_mod(self, name):
            tv = self.tv_mods
            if not tv.exists(name):
                self.q_mods.set("")  # clear the search filter so the mod becomes visible
            if tv.exists(name):
                tv.selection_set(name)
                tv.see(name)

        # ---- conflict tooltip on mod rows
        def _mod_tooltip(self, event):
            row = self.tv_mods.identify_row(event.y)
            names = sorted(getattr(self, "_mod_partners", {}).get(row, ())) if row else []
            if not names:
                self._hide_mod_tooltip()
                return
            text = self._tr("Conflicts with: {mods}", mods=", ".join(names))
            tip = getattr(self, "_mod_tip", None)
            if tip is None:
                tip = tk.Toplevel(self)
                tip.overrideredirect(True)
                tip.attributes("-topmost", True)
                self._mod_tip_lbl = tk.Label(tip, padx=6, pady=2, font=("Segoe UI", 9),
                                             relief="flat", borderwidth=1)
                self._mod_tip_lbl.pack()
                self._mod_tip = tip
            lbl = self._mod_tip_lbl
            c = getattr(self, "_det_colors", {})
            lbl.configure(text=text, bg=self._panel_bg, fg=c.get("fg", "#E0E0E0"),
                          highlightthickness=1, highlightbackground=c.get("secondary", "#666666"))
            tip.geometry(f"+{event.x_root + 14}+{event.y_root + 16}")
            tip.deiconify()

        def _hide_mod_tooltip(self):
            tip = getattr(self, "_mod_tip", None)
            if tip is not None:
                tip.withdraw()

        def _build_mods(self):
            p = self.tab_mods
            self._btns(p, (("Install Files...", self.install_files), ("Install Folder...", self.install_dir),
                           ("Install with Dependencies...", self.install_with_deps_ui),
                           ("Install URL...", self.install_url), ("Enable", self.enable),
                           ("Disable", self.disable), ("Uninstall", self.remove),
                           ("View Files", self.show_files), ("Conflicts", self.show_conflicts)))

            filter_frame = ttk.Frame(p)
            filter_frame.pack(fill="x", pady=(0, 8))
            ttk.Label(filter_frame, text="Search: ", style="Secondary.TLabel").pack(side="left")
            self.q_mods = tk.StringVar()
            e = ttk.Entry(filter_frame, textvariable=self.q_mods)
            e.pack(side="left", fill="x", expand=True)
            self.q_mods.trace_add("write", lambda *a: self.refresh_mods())
            self.update_items = {}
            self.update_status = ttk.Label(filter_frame, text="Vault updates: not checked", style="Secondary.TLabel")
            self.update_status.pack(side="right", padx=(6, 2))
            ttk.Button(filter_frame, text="Update Selected", command=self.update_selected_ui).pack(side="right", padx=2)
            ttk.Button(filter_frame, text="Check Updates", command=self.check_updates_ui).pack(side="right", padx=2)

            # Detail-panel state (must exist before any <<TreeviewSelect>> fires)
            self._mod_detail_tags = []
            self._detail_expanded = set()
            self._mod_partners = {}
            self._mod_conflicts = {}

            # Legend under the table (packed bottom-first so the tree fills above it)
            # Paned: table+legend (left) | detail panel with conflicts (right)
            paned = ttk.PanedWindow(p, orient="horizontal")
            paned.pack(fill="both", expand=True)
            left = ttk.Frame(paned)
            paned.add(left, weight=3)
            right = ttk.Frame(paned, padding=6)
            paned.add(right, weight=1)
            right.configure(width=300)

            leg = ttk.Frame(left)
            leg.pack(fill="x", side="bottom", pady=(4, 0))
            self._legend_labels = {}
            for st in ("active", "disabled", "conflict"):
                lbl = tk.Label(leg, text=f"{STATE_SYMBOLS[st]} {self._tr(STATE_LABELS[st])}",
                               fg=self._state_palette[st][0], bg=self._panel_bg,
                               font=("Segoe UI", 10))
                lbl.pack(side="left", padx=(0, 14))
                self._legend_labels[st] = lbl

            self.tv_mods = self._tree(left, ("name", "status", "files", "date", "source"),
                                      (260, 150, 70, 100, 340))
            for c in ("name", "status", "files", "date", "source"):
                self.tv_mods.heading(c, text=c.title())
            self._config_mod_tags()
            self.tv_mods.bind("<<TreeviewSelect>>", self._mods_select)
            self.tv_mods.bind("<Motion>", self._mod_tooltip)
            self.tv_mods.bind("<Leave>", lambda e: self._hide_mod_tooltip())
            # Small state-color strip drawn over the left edge of the selected row
            self._state_mark = tk.Frame(self.tv_mods.master, width=4, highlightthickness=0)
            self._state_mark.place_forget()

            # Detail panel: mod info + Conflicts section (click a mod name to select it)
            ttk.Label(right, text="Details", style="Secondary.TLabel").pack(anchor="w")
            self.mod_det = tk.Text(right, wrap="word", state="disabled", font=("Segoe UI", 10),
                                   relief="flat", borderwidth=0, padx=4, pady=4)
            self.mod_det.pack(fill="both", expand=True, pady=(2, 0))
            self.mod_det.bind("<Motion>", self._detail_motion)
            self._config_mod_detail_tags()

        def _build_content(self):
            p = self.tab_cont
            f = ttk.Frame(p)
            f.pack(fill="x", pady=(0, 8))
            self.cat = ttk.Combobox(f, state="readonly", values=["(All)"] + CONTENT_DIRS, width=16)
            self.cat.current(0)
            self.cat.pack(side="left")
            self.cat.bind("<<ComboboxSelected>>", lambda e: self.refresh_content())
            
            self.q_cont = tk.StringVar()
            e = ttk.Entry(f, textvariable=self.q_cont)
            e.pack(side="left", fill="x", expand=True, padx=8)
            self.q_cont.trace_add("write", lambda *a: self.refresh_content())
            
            ttk.Button(f, text="Inspect Module...", command=self.inspect_module_ui).pack(side="left", padx=2)
            ttk.Button(f, text="HAK Conflicts...", command=self.hak_conflicts_ui).pack(side="left", padx=2)
            ttk.Button(f, text="Clean Up", command=self.do_cleanup).pack(side="left", padx=2)
            
            self.lbl_cont = ttk.Label(f, style="Secondary.TLabel")
            self.lbl_cont.pack(side="left")
            self.tv_cont = self._tree(p, ("folder", "file", "size", "mod"), (110, 520, 90, 220))
            for c in ("folder", "file", "size", "mod"):
                self.tv_cont.heading(c, text=c.title())

        def _build_profiles(self):
            p = self.tab_prof
            ttk.Label(p, text="Profiles allow you to save and switch between different sets of active mods.",
                      style="Secondary.TLabel").pack(anchor="w", pady=(5, 10))
            self._btns(p, (("Save Current Profile...", self.prof_save), ("Apply Selected", self.prof_apply),
                           ("Delete Profile", self.prof_del)))
            self.lb_prof = tk.Listbox(p, font=("Segoe UI", 10), borderwidth=1, relief="solid")
            self.lb_prof.pack(fill="both", expand=True, pady=5)

        def _build_backups(self):
            p = self.tab_bak
            ttk.Label(p, text="Manage backups of your save games and characters.",
                      style="Secondary.TLabel").pack(anchor="w", pady=(5, 10))
            self._btns(p, (("Create New Backup", self.bak_make), ("Restore Selected", self.bak_restore),
                           ("Open Backups Folder", lambda: self.lib and open_path(self.lib.base / "backups"))))
            self.lb_bak = tk.Listbox(p, font=("Segoe UI", 10), borderwidth=1, relief="solid")
            self.lb_bak.pack(fill="both", expand=True, pady=5)

            ttk.Separator(p, orient="horizontal").pack(fill="x", pady=6)
            ttk.Label(p, text="Save sets (per mod/campaign):", style="Secondary.TLabel").pack(anchor="w")
            self.lb_saves = tk.Listbox(p, font=("Segoe UI", 10), borderwidth=1, relief="solid", height=6)
            self.lb_saves.pack(fill="x", pady=4)
            bf = ttk.Frame(p)
            bf.pack(fill="x")
            for txt, fn in (("List", self.saves_list_ui), ("Switch", self.saves_switch_ui),
                            ("Archive", self.saves_archive_ui), ("Restore", self.saves_restore_ui)):
                ttk.Button(bf, text=txt, command=fn).pack(side="left", padx=2)

        def refresh_saves(self):
            if not hasattr(self, "lb_saves") or not self.lib:
                return
            self.lb_saves.delete(0, "end")
            rows, active = self.lib.saves_list()
            self.lb_saves.insert("end", self._tr("Active: {active}", active=active or "(none)"))
            for sub, rel, size, owner in rows[:200]:
                self.lb_saves.insert("end", self._tr("{owner} | {folder}/{file} ({size} B)",
                                                       owner=owner, folder=sub, file=rel, size=size))

        def saves_list_ui(self):
            if not self._need_lib():
                return
            self.refresh_saves()
            rows, active = self.lib.saves_list()
            text = "\n".join(self._tr("{owner} | {folder}/{file} ({size} B)",
                                      owner=owner, folder=sub, file=rel, size=size)
                               for sub, rel, size, owner in rows)
            self._text_window(self._tr("Save sets"), text or self._tr("No saves."))

        def saves_switch_ui(self):
            if not self._need_lib():
                return
            mod = simpledialog.askstring(self._tr("Switch saves"), self._tr("Mod/campaign name:"))
            if mod:
                self.guard(self.lib.saves_switch, mod)
                self.log(f"Saves switched to '{mod}'")
                self.refresh_saves()

        def saves_archive_ui(self):
            if not self._need_lib():
                return
            mod = simpledialog.askstring(self._tr("Archive saves"), self._tr("Mod/campaign name:"))
            if mod:
                p = self.guard(self.lib.saves_archive, mod)
                if p:
                    self.log(f"Archived saves: {p}")
                    self.refresh_saves()

        def saves_restore_ui(self):
            if not self._need_lib():
                return
            mod = simpledialog.askstring(self._tr("Restore saves"), self._tr("Mod/campaign name:"))
            if mod:
                froma = messagebox.askyesno(self._tr("From archive?"), self._tr("Restore from compressed archive?"))
                self.guard(self.lib.saves_restore, mod, from_archive=froma)
                self.log(f"Restored saves for '{mod}'")
                self.refresh_saves()

        def _build_settings(self):
            p = self.tab_set
            ttk.Label(p, text=self._tr("Language:")).pack(anchor="w", pady=(4, 2))
            self.language_labels = {self._tr("English"): "en", self._tr("Spanish"): "es"}
            current_language = self._tr("English" if self.selected_language == "en" else "Spanish")
            self.v_language = tk.StringVar(value=current_language)
            language_box = ttk.Combobox(p, state="readonly", values=list(self.language_labels),
                                        textvariable=self.v_language, width=18)
            language_box.pack(anchor="w", pady=(0, 8))
            language_box.bind("<<ComboboxSelected>>", self._language_changed)

            ttk.Checkbutton(p, text="Dark Mode",
                            variable=self.v_dark, command=self.save_settings).pack(anchor="w", pady=8)
            
            ttk.Checkbutton(p, text="Lowercase file names for hak/tlk/override (Recommended for Linux)",
                            variable=self.v_lower, command=self.save_settings).pack(anchor="w", pady=8)
            
            ttk.Label(p, text="When a file already exists during installation:", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(15, 5))
            for v, t in (("ask", "Ask every time"), 
                         ("overwrite", "Overwrite (Backup will be created and restored on uninstall)"),
                         ("skip", "Skip existing files")):
                ttk.Radiobutton(p, text=t, value=v, variable=self.v_policy,
                                command=self.save_settings).pack(anchor="w", padx=20, pady=2)
            
            ttk.Checkbutton(p, text="Convert BIK to WBM for EE (requires FFmpeg)",
                            variable=self.v_convert_bik, command=self.save_settings).pack(anchor="w", pady=8)
            ttk.Checkbutton(p, text="Basic mode (restart required)",
                            variable=self.v_basic, command=self.save_settings).pack(anchor="w", pady=8)
            ttk.Button(p, text="Convert BIK files now", command=self.convert_bik_ui).pack(anchor="w", pady=4)
            
            ttk.Separator(p, orient="horizontal").pack(fill="x", pady=20)
            
            ttk.Button(p, text="Change Game Data Folder...",
                       command=self.change_user).pack(anchor="w", pady=5)
            ttk.Label(p, text=f"Config location: {_config.CFG}", style="Secondary.TLabel").pack(anchor="w", pady=5)
            try:
                from .files import find_7zip, sevenzip_version
            except Exception:
                from nwnmods.files import find_7zip, sevenzip_version
            p7, src = find_7zip()
            ver = sevenzip_version()
            ttk.Label(p, text=f"7-Zip: {ver or p7 or 'not found'} ({src})", style="Secondary.TLabel").pack(anchor="w", pady=5)

            ttk.Separator(p, orient="horizontal").pack(fill="x", pady=20)

            # ---- NWN start screen (main menu background)
            ttk.Label(p, text="Game start screen (main menu background):",
                      font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(5, 3))
            self.lbl_startscreen = ttk.Label(p, text="", style="Secondary.TLabel")
            self.lbl_startscreen.pack(anchor="w", pady=2)
            bf = ttk.Frame(p)
            bf.pack(anchor="w", pady=4)
            ttk.Button(bf, text="Choose image...", command=self.startscreen_choose_ui).pack(side="left", padx=(0, 6))
            ttk.Button(bf, text="Restore original", command=self.startscreen_restore_ui).pack(side="left")
            self.refresh_startscreen_label()

            # ---- App splash screen
            ttk.Label(p, text="App splash screen on startup:",
                      font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(15, 3))
            self.v_splash = tk.BooleanVar(value=load_cfg().get("splash_enabled", False))
            ttk.Checkbutton(p, text="Show splash window when the app starts",
                            variable=self.v_splash,
                            command=self.save_settings).pack(anchor="w", pady=2)
            sf = ttk.Frame(p)
            sf.pack(anchor="w", pady=4)
            ttk.Button(sf, text="Choose splash image...", command=self.splash_choose_ui).pack(side="left", padx=(0, 6))
            ttk.Button(sf, text="Clear", command=self.splash_clear_ui).pack(side="left")
            self.lbl_splash = ttk.Label(p, text="", style="Secondary.TLabel")
            self.lbl_splash.pack(anchor="w", pady=2)
            self.refresh_splash_label()

            ttk.Separator(p, orient="horizontal").pack(fill="x", pady=20)

            ttk.Button(p, text=f"About NITREWRITTEN {VERSION}...",
                       command=self.show_about).pack(anchor="w", pady=4)

        # ---- utilidades
        def log(self, msg):
            self.logbox.configure(state="normal")
            self.logbox.insert("end", f"{datetime.now():%H:%M:%S}  {msg}\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
            print(msg)

        def guard(self, fn, *a):
            try:
                self.configure(cursor="watch")
                self.update_idletasks()
                return fn(*a)
            except Err as e:
                self.log(f"\u2718 {e}")
                messagebox.showerror(self._tr("NWN Mod Manager"), str(e))
            except Exception as e:  # noqa: BLE001
                self.log(f"\u2718 Unexpected error: {e!r}")
                messagebox.showerror(self._tr("Unexpected error"), repr(e))
            finally:
                self.configure(cursor="")

        def save_settings(self):
            # re-read from disk and apply only the Settings tab fields (see config.update_settings)
            self.cfg = _config.update_settings(
                self.v_lower.get(), self.v_policy.get(), self.v_dark.get(), self.v_convert_bik.get(),
                self.v_basic.get(),
                splash_enabled=self.v_splash.get() if hasattr(self, "v_splash") else None,
                game_root=self.game.root if self.game is not None else None,
                language=self.selected_language)
            self._apply_theme()
            if self.selected_language != self.language and not self._language_restart_notified:
                self._language_restart_notified = True
                messagebox.showinfo(self._tr("Restart required"), self._tr("Restart the app to apply the selected language."))

        def _language_changed(self, _event=None):
            self.selected_language = self.language_labels.get(self.v_language.get(), self.language)
            self.save_settings()

        # ---- NWN start screen + app splash (Settings)
        def refresh_startscreen_label(self):
            if not hasattr(self, "lbl_startscreen"):
                return
            if not self.lib:
                self.lbl_startscreen.configure(text=self._tr("No game folder selected."))
                return
            cur = self.lib.current_start_screen()
            if cur:
                self.lbl_startscreen.configure(text=self._tr("Custom: {path} ({size} bytes)",
                                                               path=cur["path"], size=cur["size"]))
            else:
                self.lbl_startscreen.configure(text=self._tr("Game default (no custom image)"))

        def startscreen_choose_ui(self):
            if not self._need_lib():
                return
            p = filedialog.askopenfilename(
                title=self._tr("Select start screen image"),
                filetypes=_localized_filetypes([("Images", "*.png *.jpg *.jpeg *.bmp *.tga *.webp"),
                                                ("All files", "*.*")], self.language))
            if not p:
                return
            dst = self.guard(self.lib.set_start_screen, p)
            if dst:
                self.log(f"Start screen installed: {dst}")
                self.refresh_startscreen_label()

        def startscreen_restore_ui(self):
            if not self._need_lib():
                return
            if not self.lib.current_start_screen():
                messagebox.showinfo(self._tr("Start screen"), self._tr("No custom start screen in use."))
                return
            if not messagebox.askyesno(self._tr("Restore start screen"),
                                       self._tr("Remove the custom start screen?\n\n"
                                                "It will be kept in .nwnmods/trash/ so you can restore it later.")):
                return
            if self.guard(self.lib.restore_start_screen):
                self.log("Custom start screen removed (kept in .nwnmods/trash/)")
                self.refresh_startscreen_label()

        def refresh_splash_label(self):
            if not hasattr(self, "lbl_splash"):
                return
            cfg = load_cfg()
            img = cfg.get("splash_image") or "(none)"
            ms = cfg.get("splash_ms", 2000)
            self.lbl_splash.configure(text=self._tr("Image: {image}  |  {milliseconds} ms",
                                                    image=img, milliseconds=ms))

        def splash_choose_ui(self):
            p = filedialog.askopenfilename(
                title=self._tr("Select splash image"),
                filetypes=_localized_filetypes([("Images", "*.png *.jpg *.jpeg *.bmp *.gif"),
                                                ("All files", "*.*")], self.language))
            if not p:
                return
            cfg = load_cfg()
            cfg["splash_image"] = str(p)
            cfg["splash_enabled"] = True
            save_cfg(cfg)
            if hasattr(self, "v_splash"):
                self.v_splash.set(True)
            self.log(f"Splash image set: {p}")
            self.refresh_splash_label()

        def splash_clear_ui(self):
            cfg = load_cfg()
            cfg["splash_image"] = None
            save_cfg(cfg)
            self.refresh_splash_label()

        def ask_conflict(self, conf):
            return _ask_conflict(self.v_policy.get(), conf, self.language)

        # ---- instalaciones
        def detect(self, initial_user=None):
            self.games = self.guard(detect_all, self.cfg) or []
            if isinstance(initial_user, (str, Path)):
                self.games.insert(0, Game(initial_user, "Custom", "manual", initial_user))
            self.combo["values"] = [g.label for g in self.games]
            self.log(f"Installations detected: {len(self.games)}")
            if not self.games:
                self.game = self.lib = None
                self.status_left.configure(text=self._tr("No installations found. Use 'Add...' to manually locate your game folder."))
                self.refresh_all()
                return
            last = self.cfg.get("last")
            idx = next((i for i, g in enumerate(self.games) if str(g.root) == last), 0)
            self.combo.current(idx)
            self.set_game(idx)

        def add_folder(self):
            d = filedialog.askdirectory(title=self._tr("NWN Installation or Data Folder"))
            if not d:
                return
            ed = classify(Path(d))
            if ed:
                self.cfg["manual"].append({"root": d, "edition": ed})
            elif messagebox.askyesno(self._tr("Unknown Folder"),
                                     self._tr("This doesn't look like a standard NWN installation. Use it as a data folder "
                                              "(where hak, override, modules... are located)?")):
                self.cfg["manual"].append({"root": d, "edition": "Custom", "user": d})
            else:
                return
            save_cfg(self.cfg)
            self.detect()

        def set_game(self, i):
            self.game = self.games[i]
            self.lib = Library(self.game.user)
            self.cfg["last"] = str(self.game.root)
            save_cfg(self.cfg)
            self.status_left.configure(text=self._tr("Game data: {path}", path=self.game.user))
            ip = self.cfg.setdefault("installations", {}).setdefault(str(self.game.root), {})
            self.v_lower.set(ip.get("lowercase", self.cfg.get("lowercase", True)))
            self.v_policy.set(ip.get("policy", self.cfg.get("policy", "ask")))
            want = "NWN 1" if self.game.edition == "Diamond" else "NWN:EE"
            if not self.vault_items:
                self.v_game.set(want)
            self.refresh_all()

        def change_user(self):
            if not self.game:
                return
            d = filedialog.askdirectory(title=self._tr("Select Game Data Folder (hak, override, modules...)") )
            if d:
                self.cfg["user_override"][str(self.game.root)] = d
                save_cfg(self.cfg)
                self.game.user = Path(d)
                self.set_game(self.combo.current())

        def play(self):
            if self.game and self.lib:
                self.lib.start_playtime(self.lib.active_save_mod())
                proc = self.guard(launch, self.game)
                if proc is not None:
                    def watcher():
                        try:
                            proc.wait()
                        except Exception:
                            pass
                        try:
                            self.lib.end_playtime()
                        except Exception:
                            pass
                        errs = []
                        try:
                            errs = self.lib.nwn_log_errors()
                        except Exception:
                            errs = []
                        if errs:
                            msg = "\\n".join(errs[:20])
                            try:
                                self.after(0, lambda m=msg: messagebox.showwarning(self._tr("NWN log"), m))
                            except Exception:
                                pass
                    import threading
                    threading.Thread(target=watcher, daemon=True).start()

        # ---- refrescos
        def refresh_all(self):
            self.refresh_mods()
            self.refresh_content()
            self.refresh_profiles()
            self.refresh_backups()
            self.refresh_saves()
            if hasattr(self, "status_right") and self.lib:
                self.status_right.configure(text=self._tr("{count} mods", count=len(self.lib.mods)))

        def refresh_mods(self):
            self.tv_mods.delete(*self.tv_mods.get_children())
            if not self.lib:
                self._mod_partners = {}
                self._mod_conflicts = {}
                self._update_mod_mark()
                return
            self._mod_conflicts = self.lib.conflicts_by_mod()
            partners = conflict_partners(self.lib.conflicts_report())
            self._mod_partners = partners
            q = self.q_mods.get().lower()
            for n, m in self.lib.mods.items():
                hay = f"{n} {m.get('notes','')} {m.get('author','')}".lower()
                if q in hay:
                    state = mod_state(m["enabled"], n in partners)
                    label = self._tr(STATE_LABELS[state])
                    if state == "conflict":
                        label += f" ({len(partners[n])})"
                    status = f"{STATE_SYMBOLS[state]} {label}"
                    self.tv_mods.insert("", "end", iid=n, values=(
                        n, status, len(m["files"]),
                        m["date"][:10], m["source"] if m["source"].startswith("http") else Path(m["source"]).name),
                        tags=(state,))
            self._mods_select()

        def refresh_content(self):
            self.tv_cont.delete(*self.tv_cont.get_children())
            self.lbl_cont.configure(text="")
            if not self.lib:
                return
            cat = self.cat.get()
            rows = self.lib.scan(None if cat in {self._tr("(All)"), "(all)"} else cat)
            q = self.q_cont.get().lower()
            shown = [r for r in rows if q in r[1].lower() or q in r[3].lower()]
            for sub, key, size, owner in shown[:5000]:
                self.tv_cont.insert("", "end", values=(sub, key, f"{size / 1024:,.0f} KB", owner))
            count_text = (self._tr("{count} files (showing 5000)", count=len(shown)) if len(shown) > 5000
                          else self._tr("{count} files", count=len(shown)))
            self.lbl_cont.configure(text=count_text)

        def refresh_profiles(self):
            self.lb_prof.delete(0, "end")
            if self.lib:
                for p, ms in self.lib.d["profiles"].items():
                    self.lb_prof.insert("end", self._tr("{profile}  ({count} mods)", profile=p, count=len(ms)))

        def refresh_backups(self):
            self.lb_bak.delete(0, "end")
            if self.lib:
                for b in self.lib.backups():
                    self.lb_bak.insert("end", b.name)

        # ---- acciones de mods
        def selected(self):
            s = list(self.tv_mods.selection())
            if not s:
                messagebox.showinfo(self._tr("NITREWRITTEN"), self._tr("Please select one or more mods from the list."))
            return s

        def _need_lib(self):
            if not self.lib:
                messagebox.showinfo(self._tr("NITREWRITTEN"), self._tr("Please select or add a game installation first."))
            return self.lib

        def do_install(self, paths):
            for p in paths:
                n = self.guard(self.lib.install, p, None, self.v_lower.get(), self.ask_conflict)
                if n:
                    self.log(f"\u2714 Installed: {n}")
                    self._log_skipped()
            self.refresh_all()

        def _log_skipped(self):
            for line in skipped_report(self.lib.last_skipped):
                self.log(line)

        def install_files(self):
            if not self._need_lib():
                return
            ps = filedialog.askopenfilenames(title=self._tr("Select Mod Files"),
                                             filetypes=_localized_filetypes(MOD_FILETYPES, self.language))
            if ps:
                self.do_install(ps)

        def install_with_deps_ui(self):
            if not self._need_lib():
                return
            path = filedialog.askopenfilename(title=self._tr("Select a mod archive or module"),
                                              filetypes=_localized_filetypes(MOD_FILETYPES, self.language))
            if not path:
                return
            self.bg(lambda: self.lib.plan_install(path), self._dependency_plan_dialog,
                    lambda e: messagebox.showerror(self._tr("Dependency Plan"), str(e)))

        def _dependency_plan_dialog(self, plan):
            window = tk.Toplevel(self)
            window.title(self._tr("Dependency Plan"))
            window.geometry("720x520")
            ttk.Label(window, text=self._tr("Review the plan. Nothing will be installed until you confirm."),
                      style="Secondary.TLabel").pack(anchor="w", padx=10, pady=(10, 4))
            body = ttk.Frame(window)
            body.pack(fill="both", expand=True, padx=10, pady=6)
            canvas = tk.Canvas(body, highlightthickness=0)
            scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
            rows = ttk.Frame(canvas)
            rows.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.create_window((0, 0), window=rows, anchor="nw")
            canvas.configure(yscrollcommand=scrollbar.set)
            canvas.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")
            selections = {}
            items = plan["items_by_key"]
            for key in plan["order"]:
                item = items[key]
                var = tk.BooleanVar(value=True)
                confidence = self._tr(item["confidence"].title())
                label = f"{item['name']}  [{confidence}]  —  {item.get('file_name') or item.get('source') or item.get('url')}"
                check = ttk.Checkbutton(rows, text=label, variable=var)
                check.pack(anchor="w", pady=2)
                if key == plan["root"]:
                    check.state(["disabled"])
                selections[key] = var
            for item in plan["items"]:
                if item["installed"]:
                    ttk.Label(rows, text=self._tr("Already installed: {name}", name=item["name"]),
                              style="Secondary.TLabel").pack(anchor="w", pady=2)
            if not plan["order"]:
                ttk.Label(rows, text=self._tr("Nothing new needs installation."),
                          style="Secondary.TLabel").pack(anchor="w", pady=4)
            if plan["unresolved"]:
                ttk.Label(rows, text=self._tr("Unresolved requirements:"), foreground="#b04040").pack(anchor="w", pady=(8, 2))
                for issue in plan["unresolved"]:
                    text = f"{issue['name']}: {issue['reason']}"
                    if issue["candidates"]:
                        text += " — " + self._tr("candidates: {candidates}",
                                                  candidates=", ".join(item["title"] for item in issue["candidates"]))
                    ttk.Label(rows, text=text, wraplength=660).pack(anchor="w", pady=1)

            buttons = ttk.Frame(window)
            buttons.pack(fill="x", padx=10, pady=(4, 10))

            def confirm():
                selected = [key for key, var in selections.items() if var.get()]
                if not selected:
                    return messagebox.showinfo(self._tr("Dependency Plan"),
                                               self._tr("Select at least the root mod to install."))
                if len(selected) != len(selections) and not messagebox.askyesno(
                        self._tr("Partial Dependency Plan"),
                        self._tr("Unchecked dependencies will not be installed. Continue?")):
                    return
                installed = self._execute_dependency_plan(plan, selected)
                if installed is not None:
                    window.destroy()

            install = ttk.Button(buttons, text=self._tr("Install Selected"), command=confirm)
            install.pack(side="right", padx=4)
            ttk.Button(buttons, text=self._tr("Cancel"), command=window.destroy).pack(side="right", padx=4)
            if not plan["ready"] or not selections:
                install.state(["disabled"])

        def _execute_dependency_plan(self, plan, selected):
            installed = self.guard(lambda: self.lib.execute_install_plan(
                plan, selected=selected, lowercase=self.v_lower.get(), on_conflict=self.ask_conflict))
            if installed is None:
                return None
            for name in installed:
                self.log(f"Installed dependency plan item: {name}")
            self.refresh_all()
            return installed

        def check_updates_ui(self):
            if not self._need_lib():
                return
            self.update_status.configure(text=self._tr("Checking Vault updates..."))
            self.bg(lambda: check_updates(self.lib), self._updates_loaded,
                    lambda e: self._updates_failed(e))

        def _updates_loaded(self, updates):
            self.update_items = {item["name"]: item for item in updates}
            status = self._tr("{count} Vault update" if len(updates) == 1 else "{count} Vault updates",
                              count=len(updates))
            if not updates.complete:
                status += self._tr(" (catalog incomplete)")
            self.update_status.configure(text=status)
            self.log(status)

        def _updates_failed(self, error):
            self.update_status.configure(text=self._tr("Vault update check failed"))
            self.log(f"Vault update check failed: {error}")
            messagebox.showerror(self._tr("Vault Updates"), str(error))

        def update_selected_ui(self):
            if not self._need_lib():
                return
            selection = self.tv_mods.selection()
            if not selection:
                return messagebox.showinfo(self._tr("Update Mod"), self._tr("Select an installed mod first."))
            name = selection[0]
            update = self.update_items.get(name)
            if update is None:
                if not self.update_items:
                    self.check_updates_ui()
                    return messagebox.showinfo(
                        self._tr("Update Mod"), self._tr("Checking for updates; click Update Selected again when complete."))
                return messagebox.showinfo(self._tr("Update Mod"), self._tr("No newer Vault version found for {name}.", name=name))
            self.bg(lambda: self.lib.update_plan(name, update), self._update_plan_ready,
                    lambda e: messagebox.showerror(self._tr("Update Mod"), str(e)))

        def _update_plan_ready(self, plan):
            if not plan["ready"]:
                if not plan["files"]:
                    return messagebox.showerror(self._tr("Update Mod"), plan["reason"])
                choices = "\n".join(f"{index + 1}. {file['name']}" for index, file in enumerate(plan["files"]))
                choice = simpledialog.askinteger(self._tr("Choose Update File"),
                                                 self._tr("Select a direct file:\n{choices}", choices=choices),
                                                 minvalue=1, maxvalue=len(plan["files"]), parent=self)
                if choice is None:
                    return
                file_url = plan["files"][choice - 1]["url"]
                update = self.update_items.get(plan["name"])
                self.bg(lambda: self.lib.update_plan(plan["name"], update, file_url),
                        self._update_plan_ready, lambda e: messagebox.showerror(self._tr("Update Mod"), str(e)))
                return
            if not messagebox.askyesno(
                    self._tr("Confirm Update"),
                    self._tr("Install the newer Vault version of {name}?\n\n"
                             "The current version and downloaded archive will be retained in .nwnmods/trash/.",
                             name=plan["name"])):
                return
            result = self.guard(lambda: self.lib.execute_update(
                plan["name"], plan, lowercase=self.v_lower.get(), on_conflict=self.ask_conflict))
            if result is None:
                return
            self.log(self._tr("Updated {name}; previous version retained in {path}.",
                              name=result["name"], path=result["backup_dir"]))
            self.update_items.pop(result["name"], None)
            count = len(self.update_items)
            self.update_status.configure(text=self._tr("{count} Vault update" if count == 1 else "{count} Vault updates",
                                                       count=count))
            self.refresh_all()

        def inspect_module_ui(self):
            if not self._need_lib():
                return
            path = filedialog.askopenfilename(
                title=self._tr("Inspect NWN module"),
                filetypes=_localized_filetypes([("NWN Modules", "*.mod"), ("All files", "*.*")], self.language))
            if not path:
                return
            info = self.guard(inspect_module, path)
            if info is None:
                return
            requirements = self.guard(module_requirements, info, self.lib.user, self.lib._aliases())
            if requirements is None:
                return
            lines = [self._tr("Module: {name}", name=info["name"]), "", self._tr("Module requirements")]
            if requirements:
                for requirement in requirements:
                    status = self._tr("INSTALLED" if requirement["installed"] else "MISSING")
                    lines.append(f"{requirement['kind']} {requirement['name']}: {status}")
            else:
                lines.append(self._tr("No haks or custom TLK required."))
            self._text_window(self._tr("Module Inspector"), "\n".join(lines))
            self.log(f"Inspected module: {info['name']}")

        def hak_conflicts_ui(self):
            if not self._need_lib():
                return
            paths = filedialog.askopenfilenames(
                title=self._tr("Select a module or HAK files"),
                filetypes=_localized_filetypes([("NWN Modules and HAKs", "*.mod *.hak"),
                                                ("All files", "*.*")], self.language))
            if not paths:
                return
            items = paths[0] if len(paths) == 1 and Path(paths[0]).suffix.casefold() == ".mod" else paths
            result = self.guard(hak_conflicts, items, self.lib.user, self.lib._aliases())
            if result is not None:
                self._hak_conflicts_window(result)

        def _hak_conflicts_window(self, result):
            window = tk.Toplevel(self)
            window.title(self._tr("HAK Resource Conflicts"))
            window.geometry("1100x580")
            ttk.Label(window, text=self._tr("The first listed hak wins when resources are duplicated."),
                      style="Secondary.TLabel").pack(anchor="w", padx=8, pady=6)
            panes = ttk.Panedwindow(window, orient="horizontal")
            panes.pack(fill="both", expand=True, padx=6, pady=6)
            summary_frame = ttk.Frame(panes)
            details_frame = ttk.Frame(panes)
            panes.add(summary_frame, weight=1)
            panes.add(details_frame, weight=2)
            ttk.Label(summary_frame, text=self._tr("HAK summary")).pack(anchor="w")
            summary_cols = ("hak", "resources", "won", "shadowed")
            summary = self._tree(summary_frame, summary_cols, (170, 80, 75, 85))
            for column, title in zip(summary_cols, ("HAK", "Resources", "Won", "Shadowed")):
                summary.heading(column, text=self._tr(title), command=lambda c=column: _sort_treeview(summary, c))
            for hak in result["haks"]:
                summary.insert("", "end", values=(hak["name"], hak["resources"],
                                                    hak["conflicts_won"], hak["conflicts_lost"]))

            ttk.Label(details_frame, text=self._tr("Duplicate resources")).pack(anchor="w")
            detail_cols = ("resref", "restype", "winner", "shadowed")
            details = self._tree(details_frame, detail_cols, (180, 80, 150, 260))
            for column, title in zip(detail_cols, ("ResRef", "Type", "Winner", "Shadowed by")):
                details.heading(column, text=self._tr(title), command=lambda c=column: _sort_treeview(details, c))
            for conflict in result["conflicts"]:
                details.insert("", "end", values=(conflict["resref"], conflict["restype"],
                                                    conflict["winner"], ", ".join(conflict["shadowed"])))
            if not result["conflicts"]:
                ttk.Label(details_frame, text=self._tr("No duplicated resources found."),
                          style="Secondary.TLabel").pack(anchor="w", pady=5)

        def install_dir(self):
            if self._need_lib():
                d = filedialog.askdirectory(title=self._tr("Select Unpacked Mod Folder"))
                if d:
                    self.do_install([d])

        def install_url(self):
            if not self._need_lib():
                return
            url = simpledialog.askstring(self._tr("Install from URL"), self._tr("Direct download link:"))
            if not url:
                return
            self.log(f"Downloading {url} ...")
            tmp = Path(tempfile.mkdtemp(prefix="nwnmods-"))
            
            def worker():
                try:
                    f = download(url, tmp)
                    self.after(0, lambda: (self.do_install([f]), shutil.rmtree(tmp, ignore_errors=True)))
                except Exception as e:  # noqa: BLE001
                    self.after(0, lambda err=e: (self.log(f"\u2718 Download failed: {err}"),
                                                 messagebox.showerror(self._tr("Download Failed"), str(err))))

            threading.Thread(target=worker, daemon=True).start()

        def enable(self):
            for n in self.selected():
                if guard_success(self.guard, self.lib.enable, n, self.ask_conflict):
                    self.log(f"Enabled: {n}")
            self.refresh_all()
        
        def disable(self):
            for n in self.selected():
                if guard_success(self.guard, self.lib.disable, n):
                    self.log(f"Disabled: {n}")
            self.refresh_all()
        
        def remove(self):
            s = self.selected()
            if s and messagebox.askyesno(self._tr("Uninstall"),
                                         self._tr("Uninstall {count} mod(s)?", count=len(s))):
                for n in s:
                    if guard_success(self.guard, self.lib.remove, n):
                        self.log(f"Uninstalled: {n}")
                self.refresh_all()

        def _text_window(self, title, text):
            dark = self.v_dark.get()
            bg = "#1e1e1e" if dark else "#ffffff"
            fg = "#e0e0e0" if dark else "#000000"
            w = tk.Toplevel(self)
            w.title(self._tr(title))
            w.geometry("720x460")
            w.configure(background=bg)
            try:
                if (self.res / "pluma.ico").exists():
                    w.iconbitmap(str(self.res / "pluma.ico"))
            except Exception: pass
            t = tk.Text(w, wrap="none", background="#121212" if dark else "#ffffff", foreground=fg, 
                        insertbackground=fg, borderwidth=0, highlightthickness=0)
            t.insert("1.0", text)
            t.configure(state="disabled")
            sb_y = ttk.Scrollbar(w, orient="vertical", command=t.yview)
            sb_x = ttk.Scrollbar(w, orient="horizontal", command=t.xview)
            t.configure(yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
            sb_y.pack(side="right", fill="y")
            sb_x.pack(side="bottom", fill="x")
            t.pack(fill="both", expand=True)

        def show_about(self):
            """About screen: name + version, author, repo link, third-party credits."""
            dark = self.v_dark.get()
            bg = "#1e1e1e" if dark else "#ffffff"
            fg = "#e0e0e0" if dark else "#000000"
            header = "#4DA3FF" if dark else "#1a73e8"
            secondary = "#9D9D9D" if dark else "#666666"
            w = tk.Toplevel(self)
            w.title(self._tr("About NITREWRITTEN"))
            w.geometry("620x520")
            w.configure(background=bg)
            try:
                if (self.res / "pluma.ico").exists():
                    w.iconbitmap(str(self.res / "pluma.ico"))
            except Exception:
                pass
            t = tk.Text(w, wrap="word", background=bg, foreground=fg, insertbackground=fg,
                        borderwidth=0, highlightthickness=0, padx=16, pady=14,
                        font=("Segoe UI", 10), spacing1=2, spacing3=4)
            t.tag_configure("title", foreground=header, font=("Segoe UI", 16, "bold"),
                            spacing1=6, spacing3=10)
            t.tag_configure("author", foreground=fg, font=("Segoe UI", 11), spacing3=12)
            t.tag_configure("section", foreground=header, font=("Segoe UI", 11, "bold"),
                            spacing1=10, spacing3=4)
            t.tag_configure("link", foreground=header, underline=True, font=("Segoe UI", 10))
            t.tag_configure("legal", foreground=secondary, font=("Segoe UI", 9), spacing1=12)

            t.insert("end", self._tr("NITREWRITTEN {version}\n", version=VERSION), "title")
            t.insert("end", self._tr("Made by {author}\n\n", author=AUTHOR), "author")
            t.insert("end", self._tr("Repository: "), "author")
            t.insert("end", REPO_URL + "\n", "link")
            t.insert("end", self._tr("Third-party credits\n"), "section")
            t.insert("end", self._tr(
                "- 7-Zip: archive extraction (LGPL). https://www.7-zip.org/\n"
                "  Full license text: THIRD_PARTY_LICENSES (from resources/tools/License.txt).\n"
                "- unRAR: optional .rar extraction via the unrar command-line tool (not bundled).\n"
                "- FFmpeg: optional BIK to WBM conversion (not bundled; install separately).\n"
                "- Neverwinter Vault: project catalog and images source. https://neverwintervault.org/\n"
                "- NIT (Neverwinter Nights Mod Installer Tool) by Surazal: the original tool\n"
                "  that inspired this project.\n"))
            t.insert("end",
                     "https://neverwintervault.org/project/nwn1/other/tool/"
                     "neverwinter-nights-mod-installer-tool-nit\n", "link")
            t.insert("end", self._tr(
                "\nNeverwinter Nights is a trademark of Wizards of the Coast. This project is not affiliated with Beamdog, Bioware or Wizards of the Coast.\n"),
                "legal")
            t.configure(state="disabled")
            sb = ttk.Scrollbar(w, orient="vertical", command=t.yview)
            t.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            t.pack(fill="both", expand=True)

            def _on_click(event):
                idx = t.index(f"@{event.x},{event.y}")
                if "link" in t.tag_names(idx):
                    # read the whole link line under the cursor
                    line_start = t.index(f"{idx} lineend linestart")
                    line_end = t.index(f"{idx} lineend")
                    url = t.get(line_start, line_end).strip()
                    if url.startswith("http"):
                        webbrowser.open(url)

            def _on_motion(event):
                idx = t.index(f"@{event.x},{event.y}")
                t.configure(cursor="hand2" if "link" in t.tag_names(idx) else "")

            t.bind("<Button-1>", _on_click)
            t.bind("<Motion>", _on_motion)

        def show_files(self):
            for n in self.selected()[:1]:
                m = self.lib.mods[n]
                lines = []
                req = m.get("requires") or []
                if req:
                    lines.append(self._tr("Requires: ") + ", ".join(req))
                if m.get("notes"):
                    lines.append(self._tr("Notes: ") + m["notes"])
                if m.get("rating"):
                    lines.append(self._tr("Rating: ") + str(m["rating"]))
                lines.append("")
                lines += m["files"]
                self._text_window(self._tr("{name} - {count} files", name=n, count=len(m["files"])),
                                  "\n".join(lines))

        def show_conflicts(self):
            if not self._need_lib():
                return
            grouped = self.lib.conflicts_by_mod()
            lines = []
            for n in sorted(grouped):
                for other in sorted(grouped[n]):
                    files = grouped[n][other]
                    lines.append(self._tr("{a} <-> {b} ({count} shared files)", a=n, b=other, count=len(files)))
                    lines += [f"    {f}" for f in files]
            txt = "\n".join(lines)
            self._text_window(self._tr("Mod Conflicts"), txt or self._tr("No conflicts between active mods."))

        def do_cleanup(self):
            if not self._need_lib(): return
            preview = self.lib.cleanup_preview()
            if not preview:
                messagebox.showinfo(self._tr("Clean Up"), self._tr("No unmanaged files to remove (saves and characters are protected)."))
                return
            sample = "\n".join(f"  {p}  ({s} bytes)" for p, s in preview[:20])
            more = f"\n  ... and {len(preview) - 20} more" if len(preview) > 20 else ""
            if not messagebox.askyesno(self._tr("Clean Up Preview"),
                                       self._tr("The following {count} unmanaged file(s) will be moved to a recovery folder "
                                                "(saves and characters are never touched):\n\n{sample}{more}\n\nContinue?",
                                                count=len(preview), sample=sample, more=more)):
                return
            res = self.guard(self.lib.cleanup)
            if isinstance(res, dict):
                self.log(f"Cleaned up {res['count']} unmanaged files. Recovery: {res['trash']}")
            self.refresh_all()

        def convert_bik_ui(self):
            if not self._need_lib():
                return
            files = self.lib.find_bik_without_wbm()
            if not files:
                messagebox.showinfo(self._tr("BIK Conversion"), self._tr("No .bik files without .wbm found."))
                return
            if not self.lib.ffmpeg_available():
                messagebox.showerror(self._tr("BIK Conversion"),
                                     self._tr("FFmpeg not found. Install FFmpeg or set ffmpeg_path in config."))
                return
            if not messagebox.askyesno(self._tr("BIK Conversion"),
                                       self._tr("Convert {count} .bik file(s) to .wbm?", count=len(files))):
                return
            conv = self.guard(self.lib.convert_bik, files)
            if conv:
                self.log(f"Converted {len(conv)} .bik file(s).")
                self.refresh_all()

        # ---- Vault
        def bg(self, fn, ok, err=None):
            def work():
                try:
                    r = fn()
                except Exception as e:
                    self.after(0, lambda e=e: (err or self._net_err)(e))
                    return
                self.after(0, lambda r=r: ok(r))
            threading.Thread(target=work, daemon=True).start()

        def _net_err(self, e):
            self.vault_busy = False
            self.v_lbl.configure(text=self._tr("Network error"))
            self.log(f"\u2718 {e}")

        def _tab_changed(self, _e=None):
            if self.nb.select() == str(self.tab_vault) and not self.vault_items and not self.vault_busy:
                self.vault_load()

        def _build_vault(self):
            p = self.tab_vault
            top = ttk.Frame(p)
            top.pack(fill="x", pady=(0, 4))
            self.vault_game_labels = {self._tr("NWN:EE"): "NWN:EE", self._tr("NWN 1"): "NWN 1",
                                      self._tr("All"): "All"}
            self.v_game = tk.StringVar(value=self._tr("NWN:EE"))
            g = ttk.Combobox(top, state="readonly", width=10, values=list(self.vault_game_labels),
                             textvariable=self.v_game)
            g.pack(side="left")
            g.bind("<<ComboboxSelected>>", lambda e: self.vault_load())
            self.vault_category_values = {self._tr("(All)"): None}
            self.v_cat = ttk.Combobox(top, state="readonly", width=20, values=list(self.vault_category_values))
            self.v_cat.set(self._tr("(All)"))
            self.v_cat.pack(side="left", padx=5)
            self.v_cat.bind("<<ComboboxSelected>>", lambda e: self.vault_filter())

            self.v_q = tk.StringVar()
            ttk.Label(top, text=self._tr("Search: "), style="Secondary.TLabel").pack(side="left", padx=(5, 0))
            ttk.Entry(top, textvariable=self.v_q).pack(side="left", fill="x", expand=True, padx=5)
            self.v_q.trace_add("write", lambda *a: self.vault_filter())
            ttk.Button(top, text=self._tr("Refresh"), command=lambda: self.vault_load(True)).pack(side="left", padx=2)
            self.v_lbl = ttk.Label(top, foreground="#4DA3FF", font=("Segoe UI", 9, "bold"))
            self.v_lbl.pack(side="left", padx=10)

            # Paned: table (left) | detail (right, 290px min)
            paned = ttk.PanedWindow(p, orient="horizontal")
            paned.pack(fill="both", expand=True)

            left = ttk.Frame(paned)
            paned.add(left, weight=3)
            cols = ("name", "category", "author", "posted", "votes")
            self.tv_vault = self._tree(left, cols, (330, 110, 130, 90, 60))
            for c in cols:
                self.tv_vault.heading(c, text=self._tr(c.title()), command=lambda c=c: self.vault_sort_by(c))
            self.tv_vault.bind("<<TreeviewSelect>>", self.vault_select)

            right = ttk.Frame(paned, padding=6)
            paned.add(right, weight=1)
            # min width for detail
            right.configure(width=290)

            self.v_img = ttk.Label(right, anchor="center")
            self.v_img.pack(fill="x", pady=(0, 6))
            self.v_det = tk.Text(right, height=8, wrap="word", state="disabled")
            self.v_det.pack(fill="both", expand=True)
            ttk.Label(right, text=self._tr("Files:")).pack(anchor="w", pady=(6, 0))
            self.lb_vfiles = tk.Listbox(right, height=4, exportselection=False, font=("Segoe UI", 9))
            self.lb_vfiles.pack(fill="x")
            ttk.Button(right, text=self._tr("Download & Install"), command=self.vault_install).pack(fill="x", pady=(6, 2))
            ttk.Button(right, text=self._tr("Open Page"), command=lambda: self.vault_sel and webbrowser.open(self.vault_sel["url"])).pack(fill="x")

        def vault_load(self, force=False):
            if self.vault_busy:
                return
            self.vault_busy = True
            self.v_lbl.configure(text=self._tr("Loading page 1..."))
            game_label = self.vault_game_labels.get(self.v_game.get(), "NWN:EE")
            game = VAULT_GAMES[game_label]

            def progress(page):
                self.after(0, lambda page=page: self.v_lbl.configure(text=self._tr("Loading page {page}...", page=page)))

            def ok(result):
                self.vault_busy = False
                self.vault_items = result
                self.vault_incomplete = not result.complete
                categories = sorted({i["cat"] for i in result if i["cat"]})
                self.vault_category_values = {self._tr("(All)"): None}
                self.vault_category_values.update({category: category for category in categories})
                self.v_cat.configure(values=list(self.vault_category_values))
                self.v_cat.set(self._tr("(All)"))
                self.log(f"Vault: {len(result)} projects ({game_label})")
                if self.vault_incomplete:
                    self.log(f"Vault catalog incomplete: {result.reason or 'Refresh to retry.'}")
                self.vault_filter()

            self.bg(lambda: vault_catalog(game, force, progress), ok)

        def vault_sort_by(self, col):
            cur, desc = self.vault_sort
            self.vault_sort = (col, not desc if cur == col else col in ("posted", "votes"))
            self.vault_filter()

        def vault_filter(self):
            keys = {"name": "title", "category": "cat", "author": "author", "posted": "posted", "votes": "votes"}
            col, desc = self.vault_sort
            k = keys.get(col, col)
            cat, q = self.vault_category_values.get(self.v_cat.get()), self.v_q.get().lower().strip()
            rows = [i for i in self.vault_items
                    if (cat is None or i["cat"] == cat)
                    and (not q or q in f'{i["title"]} {i["author"]} {i["desc"]} {i["cat"]}'.lower())]
            rows.sort(key=lambda i: i[k].lower() if isinstance(i[k], str) else i[k], reverse=desc)
            self.vault_shown = rows[:3000]
            self.tv_vault.delete(*self.tv_vault.get_children())
            for n, i in enumerate(self.vault_shown):
                self.tv_vault.insert("", "end", iid=str(n),
                                     values=(i["title"], i["cat"], i["author"], i["posted"], i["votes"]))
            status = self._tr("{count} results", count=len(rows)) if self.vault_items or self.vault_incomplete else ""
            if self.vault_incomplete:
                status += self._tr(" — catalog incomplete; Refresh to retry")
            self.v_lbl.configure(text=status)

        def _vtext(self, txt):
            self.v_det.configure(state="normal")
            self.v_det.delete("1.0", "end")
            self.v_det.insert("1.0", txt)
            self.v_det.configure(state="disabled")

        def vault_select(self, _e=None):
            sel = self.tv_vault.selection()
            if not sel:
                return
            it = self.vault_shown[int(sel[0])]
            self.vault_sel = it
            self.lb_vfiles.delete(0, "end")
            self.v_img.configure(image="", text="")
            self._vtext(f'{it["title"]}\n{it["author"]} \u00b7 {it["cat"]} \u00b7 {it["posted"]}\n\n'
                        f'{it["desc"]}\n\n{self._tr("Loading details...")}')
            if it["url"] in self.vault_info:
                return self._vault_details(it, self.vault_info[it["url"]])
            
            def ok(info):
                self.vault_info[it["url"]] = info
                if self.vault_sel is it:
                    self._vault_details(it, info)
            
            self.bg(lambda: vault_project_info(it["url"]), lambda i: ok(i),
                    lambda e: self._vtext(f'{it["title"]}\n\n{it["desc"]}\n\n'
                                          f'({self._tr("Could not load details: {error}", error=e)})'))

        def _vault_details(self, it, info):
            lines = [info["title"] or it["title"], ""]
            fields = _vault_fields_with_author(info["fields"], it)
            lines += [f"{self._tr(k)}: {v}" for k, v in fields.items()]
            lines += ["", info["desc"] or it["desc"]]
            if not info["files"]:
                lines += ["", self._tr("(No direct download link available. Use 'Open Page'.)")]
            self._vtext("\n".join(lines))
            self.lb_vfiles.delete(0, "end")
            for f in info["files"]:
                self.lb_vfiles.insert("end", f["name"])
            if info["files"]:
                self.lb_vfiles.selection_set(0)
            if info["image"]:
                self.bg(lambda: vault_fetch_bytes(info["image"]), lambda b: self._set_img(b, it),
                        lambda _e: None)

        def _set_img(self, data, it):
            if self.vault_sel is not it:
                return
            try:
                ph = tk.PhotoImage(data=base64.b64encode(data))
                ph = ph.subsample(max(1, -(-ph.width() // 240)), max(1, -(-ph.height() // 180)))
            except tk.TclError:
                try:  # JPG/WebP: only if Pillow is installed
                    from PIL import Image, ImageTk  # type: ignore
                    im = Image.open(io.BytesIO(data))
                    im.thumbnail((240, 180))
                    ph = ImageTk.PhotoImage(im)
                except Exception:  # noqa: BLE001
                    return
            self._img = ph
            self.v_img.configure(image=ph)

        def vault_install(self):
            if not self._need_lib():
                return
            it = self.vault_sel
            info = self.vault_info.get(it["url"]) if it else None
            if not it:
                return messagebox.showinfo(self._tr("Vault"), self._tr("Select a mod from the list."))
            if not info or not info["files"]:
                return messagebox.showinfo(self._tr("Vault"),
                                           self._tr("This project has no direct download. Use 'Open Page'."))
            sel = self.lb_vfiles.curselection()
            f = info["files"][sel[0] if sel else 0]
            name = re.sub(r'[\\/:*?"<>|]+', "-", info["title"] or it["title"]).strip()[:80]
            self.bg(lambda: self.lib.plan_install(it["url"], root_name=name,
                                                  root_file_url=f["url"], root_file_name=f["name"],
                                                  project_details=info),
                    self._dependency_plan_dialog,
                    lambda e: messagebox.showerror(self._tr("Dependency Plan"), str(e)))

        # ---- perfiles y copias
        def prof_name(self):
            s = self.lb_prof.curselection()
            return self.lb_prof.get(s[0]).rsplit("  (", 1)[0] if s else None

        def prof_save(self):
            if self._need_lib():
                n = simpledialog.askstring(self._tr("Profile"), self._tr("Profile name:"))
                if n:
                    if guard_success(self.guard, self.lib.save_profile, n):
                        self.log(f"Profile saved: {n}")
                        self.refresh_profiles()
        
        def prof_apply(self):
            n = self.prof_name()
            if n and self._need_lib():
                err = self.guard(apply_profile_safe, self.lib, n, self.ask_conflict)
                if err:
                    self.log(f"\u2718 {err}")
                    messagebox.showerror(self._tr("NWN Mod Manager"), err)
                    self.refresh_profiles()
                    return
                self.log(f"Profile applied: {n}")
                self.refresh_all()

        def prof_del(self):
            n = self.prof_name()
            if n:
                self.lib.d["profiles"].pop(n, None)
                self.lib.save()
                self.refresh_profiles()

        def bak_make(self):
            if self._need_lib():
                p = self.guard(self.lib.backup)
                if p:
                    self.log(f"\u2714 Backup created: {p.name}")
                    self.refresh_backups()
        
        def bak_restore(self):
            s = self.lb_bak.curselection()
            if s and messagebox.askyesno(self._tr("Restore"),
                                         self._tr("This will overwrite existing saves with the same name. Continue?")):
                self.guard(self.lib.restore, self.lib.base / "backups" / self.lb_bak.get(s[0]))
                self.log("\u2714 Backup restored")

    cfg = load_cfg()
    if cfg.get("basic_mode"):
        # Minimal launcher window
        language = normalize_language(cfg.get("language", "en"))

        def tr(value, **values):
            return translate(value, language, **values)
        root = tk.Tk()
        _show_splash(root, cfg)
        root.title(tr("NitRewritten - Basic"))
        root.geometry("320x230")
        ttk.Label(root, text=tr("NitRewritten"), font=("Segoe UI", 14, "bold")).pack(pady=10)
        frm = ttk.Frame(root, padding=10)
        frm.pack(fill="both", expand=True)

        def basic_install_ui():
            ps = filedialog.askopenfilenames(parent=root, title=tr("Select Mod Files"),
                                             filetypes=_localized_filetypes(MOD_FILETYPES, language))
            if not ps:
                return
            try:
                results = basic_install(ps, cfg)
            except Err as e:
                messagebox.showerror(tr("Install mod"), str(e), parent=root)
                return
            ok = [f"\u2714 {n}" for _p, n, err, _sk in results if not err]
            bad = [f"\u2718 {Path(p).name}: {err}" for p, _n, err, _sk in results if err]
            skipped = [f for _p, _n, _err, sk in results for f in sk]
            msg = "\n".join(ok + bad + ([""] + skipped_report(skipped) if skipped else []))
            (messagebox.showwarning if bad else messagebox.showinfo)(tr("Install mod"), msg, parent=root)

        def basic_launch_ui():
            try:
                launch_preferred(cfg)
            except Err as e:
                messagebox.showerror(tr("Launch Game"), str(e), parent=root)
            except Exception as e:  # noqa: BLE001
                messagebox.showerror(tr("Launch Game"), tr("Could not launch the game: {error}", error=e), parent=root)

        ttk.Button(frm, text=tr("Install mod..."), command=basic_install_ui).pack(fill="x", pady=4)
        ttk.Button(frm, text=tr("Launch Game"), command=basic_launch_ui).pack(fill="x", pady=4)
        ttk.Button(frm, text=tr("Exit"), command=root.destroy).pack(fill="x", pady=4)
        ttk.Button(frm, text=tr("Advanced >>"), command=lambda: (
            save_cfg({**load_cfg(), "basic_mode": False}), root.destroy(), run_gui(None))).pack(fill="x", pady=4)
        root.mainloop()
    else:
        try:
            setup_7zip()
        except Exception:
            pass
        app = App()
        _show_splash(app, cfg)
        app.mainloop()
