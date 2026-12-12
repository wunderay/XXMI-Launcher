"""Search installed model animations and open one on the clip window's render worker."""
from pathlib import Path
from hashlib import sha256
import json
import sys
import tkinter as tk
from tkinter import ttk

def source_settings(home):
    """Use only locally configured archive tools. Do not search executable paths."""
    if getattr(sys, 'frozen', False):
        parent = Path(sys.executable).resolve().parent
        choices = (parent / 'motion-local.json', parent.parents[1] / 'motion-local.json')
    else:
        choices = (home / 'motion-local.json', home.parents[1] / '!BUILD/ZZZ Viewer/motion-local.json')
    path = next((p for p in choices if p.is_file()), None)
    if path is None:
        return None
    cfg = json.loads(path.read_text(encoding='utf-8-sig'))
    settings = {k: Path(cfg[k]).resolve() for k in
                ('catalog_path', 'clips_dir', 'game_dir', 'cache_dir', 'reader', 'dotnet')}
    if cfg.get('index_dir'):
        settings['index_dir'] = Path(cfg['index_dir']).resolve()
    for k in ('reader','dotnet'):
        p = settings[k]
        if not p.is_file() or sha256(p.read_bytes()).hexdigest() != cfg[k+'_sha256']:
            raise ValueError(f'The configured local archive tool has changed or is missing. Check {p.name}.')
    return settings

def library(home):
    settings = source_settings(home)
    if not settings:
        return None
    from motion_library import MotionLibrary
    return MotionLibrary(**settings)

class ArchivePicker:
    def __init__(self, parent, opener, model, home):
        self.frame = ttk.Frame(parent, padding=(8, 7, 8, 0))
        self.frame.pack(fill='x')
        self.rows = []
        self.model = tk.StringVar(parent, value=model or '')
        self.query = tk.StringVar(parent)
        self.opener = opener
        self.library = None
        self.summary = ttk.Label(self.frame, wraplength=600)
        try:
            self.library = library(home)
            if self.library is None:
                self.frame.pack_forget()
                return
            entries = self.library.search()
        except Exception as err:
            self.summary.configure(text=f'Local catalog unavailable. {err}')
            self.summary.grid(row=0, column=0)
            return
        models = sorted({row['model'] for row in entries}, key=str.casefold)
        self.frame.columnconfigure(2, weight=1)
        self.frame.columnconfigure(3, weight=1)
        ttk.Label(self.frame, text='Game clips').grid(row=0, column=0, padx=(0,8))
        self.character = ttk.Combobox(self.frame, textvariable=self.model, values=models, state='readonly', width=16)
        self.character.grid(row=0, column=1, sticky='ew')
        ttk.Label(self.frame, text='Search').grid(row=0, column=2, padx=6, sticky='e')
        search = ttk.Entry(self.frame, textvariable=self.query, width=24)
        search.grid(row=0, column=3, sticky='ew')
        self.results = ttk.Combobox(self.frame, state='readonly', width=56)
        self.results.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(6,0))
        self.open_button = ttk.Button(self.frame, text='Load clip', command=self.open)
        self.open_button.grid(row=1, column=4, padx=(6,0), pady=(6,0))
        self.summary.grid(row=2, column=0, columnspan=5, sticky='w', pady=3)
        self.outfit = None
        self.use_mod = tk.BooleanVar(parent, False)
        self.mode = ttk.Checkbutton(self.frame, text='Use selected outfit', variable=self.use_mod)
        self.mode.grid(row=3, column=0, columnspan=5, sticky='w')
        self.query.trace_add('write', self.refresh)
        self.results.bind('<<ComboboxSelected>>', self.status)
        self.results.bind('<Return>', self.open)
        search.bind('<Return>', self.open)
        self.character.bind('<<ComboboxSelected>>', self.refresh)
        self.models = models
        self.select(model)

    def set_outfit(self, label, model, options, paths):
        from motion_outfit import supports
        if self.library is None:
            return
        self.outfit = (label, model, dict(options), paths) if label and supports(label) else None
        self.use_mod.set(bool(self.outfit))
        self.status()

    def select(self, model):
        if not hasattr(self, 'models'):
            return
        matches = [m for m in self.models if model and model.casefold().startswith(m.casefold())]
        self.model.set(max(matches, key=len) if matches else self.models[0])
        self.query.set('')

    def refresh(self, *_):
        rows = self.library.search(model=self.model.get(), query=self.query.get().strip())
        self.rows = sorted(rows, key=lambda x: ('_UI_Detail' not in x['name'], x['scope']!='base', x['name']))
        titles = [f"{n+1}. {r['name'].partition('_Ani_')[2] or r['name']}   /   {r['scope']}" for n,r in enumerate(self.rows)]
        self.results.set('')
        self.results.configure(values=titles)
        if titles:
            self.results.current(0)
        self.status()

    def status(self, *_):
        idx = self.results.current()
        valid = 0 <= idx < len(self.rows)
        if self.outfit and self.outfit[1] == self.model.get():
            self.mode.configure(text=f'Use selected outfit   /   {self.outfit[0]}')
            self.mode.grid()
        else:
            self.mode.grid_remove()
        self.open_button.state(['!disabled'] if valid else ['disabled'])
        if valid:
            row = self.rows[idx]
            self.summary.configure(text=f"{len(self.rows)} clips   /   {row['status']}   /   {row['block']}   /   Skeletal motion only")
        else:
            self.summary.configure(text='No clips match this search.')

    def open(self, *_):
        idx = self.results.current()
        if 0 <= idx < len(self.rows):
            use = self.outfit and self.model.get()==self.outfit[1] and self.use_mod.get()
            self.opener(('local', self.rows[idx]['id'], self.outfit if use else None))
