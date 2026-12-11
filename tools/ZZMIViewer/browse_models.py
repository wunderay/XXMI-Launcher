"""Choose a prepared mod and render it without entering machine-specific paths."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from server import MeshViewer
from switcher import LatestPreview, Switcher

def configured_mods(start):
    for parent in (start, *start.parents):
        cfg = parent / 'XXMI Launcher Config.json'
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding='utf-8-sig'))['Importers']['ZZMI']['Importer']
                importer = parent / data['importer_folder']
                path = importer / 'Mods'
                if path.is_dir():
                    return path
            except (KeyError, TypeError, OSError, ValueError):
                pass
    return None

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-dir', type=Path)
    parser.add_argument('--stock-dir', type=Path)
    parser.add_argument('--mod', help='Initial selection, if present')
    parser.add_argument('--stock', action='store_true', help='Start with the unmodified model')
    args=parser.parse_args()
    root=tk.Tk()
    root.title('ZZMI model viewer')
    root.withdraw()
    home=Path(__file__).resolve().parent
    def choose(title):
        folder=filedialog.askdirectory(parent=root,title=title)
        return Path(folder) if folder else None
    cache=args.stock_dir or home/'stock'
    if not (cache/'library.json').is_file():
        cache=choose('Choose the prepared stock library')
    assets=args.assets_dir or configured_mods(home) or choose('Choose your mods folder')
    if not assets or not cache:
        root.destroy();return
    try:
        viewer = MeshViewer(assets.resolve(), stock_dir=cache.resolve(), single_render=True)
        browser = Switcher(viewer)
        if not browser.labels:
            raise ValueError('The stock library has no mod profiles.')
        if args.mod and args.mod not in viewer.profiles:
            raise ValueError('The requested profile is missing from this library.')
    except (OSError, ValueError, KeyError) as error:
        messagebox.showerror('ZZMI model viewer', str(error), parent=root)
        root.destroy()
        return

    root.geometry(f'{min(1060, root.winfo_screenwidth()-50)}x{min(850, root.winfo_screenheight()-90)}')
    root.minsize(760, 540)
    root.configure(bg='#1c2129')
    root.columnconfigure(1, weight=1)
    root.rowconfigure(0, weight=1)
    panel = ttk.Frame(root, padding=14)
    panel.grid(row=0, column=0, sticky='nsew')
    panel.rowconfigure(3, weight=1)
    panel.columnconfigure(0, weight=1)
    ttk.Label(panel, text='Agents & models', font=('Segoe UI', 15, 'bold')).grid(sticky='w')
    query = tk.StringVar()
    search = ttk.Entry(panel, textvariable=query, width=32)
    search.grid(row=1, column=0, sticky='ew', pady=(12, 4))
    counter = tk.StringVar()
    ttk.Label(panel, textvariable=counter).grid(row=2, column=0, sticky='w', pady=(0, 6))
    listing = ttk.Frame(panel)
    listing.grid(row=3, column=0, sticky='nsew')
    roster = tk.Listbox(listing, exportselection=False, activestyle='none', width=27,
                        relief='flat', borderwidth=0, highlightthickness=0,
                        font=('Segoe UI', 11), selectbackground='#235e67', selectforeground='white')
    scroll = ttk.Scrollbar(listing, command=roster.yview)
    roster.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    roster.pack(side='left', fill='both', expand=True)
    nav = ttk.Frame(panel)
    nav.grid(row=4, column=0, sticky='ew', pady=(8, 5))
    ttk.Button(nav, text='‹  Previous', command=lambda: step(-1)).pack(side='left', expand=True, fill='x')
    ttk.Button(nav, text='Next  ›', command=lambda: step(1)).pack(side='left', expand=True, fill='x')
    ttk.Label(panel, text='PgUp / PgDn   Browse\n\N{GRAVE ACCENT}   Switch stock / mod     Ctrl+F   Find').grid(
        row=5, column=0, sticky='w', pady=(0, 14))
    checks = ttk.Frame(panel)
    checks.grid(row=6, column=0, sticky='ew')

    stage = tk.Frame(root, bg='#1c2129')
    stage.grid(row=0, column=1, sticky='nsew', padx=12, pady=12)
    stage.columnconfigure(0, weight=1)
    stage.rowconfigure(2, weight=1)
    choice = tk.StringVar(value=args.mod or browser.labels[0])
    stock = tk.BooleanVar(value=args.stock)
    preferred_stock = args.stock
    heading = tk.StringVar()
    header = tk.Frame(stage, bg='#1c2129')
    header.grid(row=0, column=0, sticky='ew')
    tk.Label(header, textvariable=heading, font=('Segoe UI', 16, 'bold'), fg='white',
             bg='#1c2129', anchor='w', width=1).pack(side='left', fill='x', expand=True)
    def choose_mode():
        nonlocal preferred_stock
        preferred_stock = stock.get()
        render()

    stock_button = ttk.Radiobutton(header, text='Stock', value=True, variable=stock, command=choose_mode)
    mod_button = ttk.Radiobutton(header, text='Mod', value=False, variable=stock, command=choose_mode)
    stock_button.pack(side='left', padx=4)
    mod_button.pack(side='left', padx=4)
    tk.Label(stage, textvariable=choice, fg='#b9ccd9', bg='#1c2129', anchor='w',
             width=1, font=('Segoe UI', 10)).grid(row=1, column=0, sticky='ew')
    picture = tk.Canvas(stage, bg='#1c2129', highlightthickness=0, width=1, height=1)
    picture.grid(row=2, column=0, sticky='nsew')
    controls = ttk.Frame(stage, padding=8)
    controls.grid(row=3, column=0, sticky='ew')
    controls.columnconfigure(1, weight=1)
    ttk.Label(controls, text='Mod option').grid(row=0, column=0, sticky='w', padx=(0, 8))
    selector = ttk.Combobox(controls, state='disabled', width=15)
    selector.grid(row=0, column=1, sticky='ew')
    setting = ttk.Combobox(controls, state='disabled', width=7)
    setting.grid(row=0, column=2, padx=6)
    reset = ttk.Button(controls, text='Reset', command=lambda: reset_options())
    reset.grid(row=0, column=3)
    camera = ttk.Frame(controls)
    camera.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(8, 0))
    yaw = tk.DoubleVar(value=12)
    ttk.Label(camera, text='Yaw °').pack(side='left', padx=(0, 6))
    angle = ttk.Spinbox(camera, from_=-180, to=180, increment=15, width=6,
                        textvariable=yaw, command=lambda: render())
    angle.pack(side='left')
    angle.bind('<Return>', lambda _: render())
    ttk.Button(camera, text='Front', command=lambda: rotate(0)).pack(side='left', padx=(8, 0))
    ttk.Button(camera, text='Back', command=lambda: rotate(180)).pack(side='left')
    ttk.Button(camera, text='Render', command=lambda: render()).pack(side='right')
    status = tk.StringVar()
    status_label = tk.Label(stage, textvariable=status, fg='#bbd5d9', bg='#1c2129', anchor='w',
                            width=1, justify='left', pady=5)
    status_label.grid(row=4, column=0, sticky='ew')
    stage.bind('<Configure>', lambda e: status_label.configure(wraplength=max(100, e.width-10)))
    pool = ThreadPoolExecutor(max_workers=1)
    previews = LatestPreview(browser)
    visible, selections = [], {}
    active_controls, image = (), None
    selection_index = {}

    def check(all_profiles=False):
        mod=None if all_profiles else choice.get()
        report_path=None
        if all_profiles:
            report_path=filedialog.asksaveasfilename(parent=root,title='Save mod diagnostics',initialfile='mod-diagnostics.json',
                                                     defaultextension='.json',filetypes=[('JSON reports','*.json')])
            if not report_path:return
        check_button.state(['disabled'])
        all_button.state(['disabled'])
        status.set('Checking geometry and textures…')
        pending=pool.submit(viewer.diagnostics,mod)
        def show():
            if not pending.done():
                root.after(100,show)
                return
            check_button.state(['!disabled'] if browser.has_mod(choice.get()) else ['disabled'])
            all_button.state(['!disabled'])
            try:
                result=pending.result()
                if all_profiles:
                    Path(report_path).write_text(json.dumps(result,indent=2),encoding='utf-8')
                    status.set('Checked '+str(result['profiles_checked'])+' profiles. '+', '.join(
                        f'{v} {k}' for k,v in result['status_counts'].items())+'.')
                    return
                report=result['profiles'][mod]
            except (ValueError,OSError) as error:
                status.set(str(error))
                return
            issues=report['findings']
            status.set(f"{mod} — {report['status']}, {len(issues)} findings")
            if not issues:
                messagebox.showinfo('Check mod',f"{report['draws']} draws checked. No structural issues found.",parent=root)
                return
            window=tk.Toplevel(root)
            window.title(mod+' — diagnostics')
            details=tk.Text(window,wrap='word',width=86,height=22,padx=10,pady=8)
            details.pack(fill='both',expand=True)
            for f in issues:
                where=f.get('section') or f.get('index_resource') or ''
                details.insert('end',f"{f['severity'].upper()}  {f['code']}\n{f['source']}  {where}\n{f['detail']}\n\n")
            details.configure(state='disabled')
        root.after(100,show)

    def fit_image(*_):
        picture.delete('all')
        picture.image = None
        w, h = picture.winfo_width(), picture.winfo_height()
        if image is not None and min(w, h) > 1:
            side = min(w, h, image.width)
            picture.image = ImageTk.PhotoImage(image.resize((side, side), Image.Resampling.LANCZOS))
            picture.create_image(w//2, h//2, image=picture.image)
        elif message:
            picture.create_text(w//2, h//2, text=message, fill='#b9ccd9', width=max(100, w-30),
                                justify='center', font=('Segoe UI', 12))

    def rotate(degrees):
        yaw.set(degrees)
        render()

    def mark_selection():
        roster.selection_clear(0, 'end')
        if choice.get() in visible:
            index = visible.index(choice.get())
            roster.selection_set(index)
            roster.activate(index)
            roster.see(index)

    def filter_models(*_):
        term = query.get().strip().casefold()
        visible[:] = [key for key in browser.labels
                      if term in (browser.model_id(key) + ' ' + key).casefold()]
        counter.set(f'{len(visible)} of {len(browser.labels)} profiles')
        roster.delete(0, 'end')
        for key in visible:
            model = browser.model_id(key)
            title = model if model_counts[model] == 1 else model + ' · ' + key
            roster.insert('end', title if browser.has_mod(key) else title + '  ·  Stock')
        mark_selection()

    def select(index):
        if visible:
            choice.set(visible[index % len(visible)])
            mark_selection()
            render()
        return 'break'

    def step(delta):
        if choice.get() in visible:
            return select(visible.index(choice.get()) + delta)
        return select(0 if delta > 0 else -1)

    def toggle(event):
        if event.widget not in (search, angle) and browser.has_mod(choice.get()):
            stock.set(not stock.get())
            choose_mode()
            return 'break'

    def show_setting(*_):
        index = selector.current()
        if index < 0 or not active_controls:
            return
        label = choice.get()
        selection_index[label] = index
        control = active_controls[index]
        setting.configure(values=[f'{n:g}' for n in control.values], state='readonly')
        setting.set(f'{selections.get(label, {}).get(control.id, control.default):g}')

    def apply_setting(*_):
        control = active_controls[selector.current()]
        state = selections.setdefault(choice.get(), {})
        selected = control.values[setting.current()]
        if selected == control.default:
            state.pop(control.id, None)
        else:
            state[control.id] = selected
        render()

    def reset_options():
        selections.pop(choice.get(), None)
        render()

    def bind_options(items):
        nonlocal active_controls
        active_controls = items
        setting.set('')
        setting.configure(state='disabled')
        selector.configure(state='disabled', values=[])
        selector.set('Stock outfit' if stock.get() else 'No static cycles')
        reset.state(['!disabled'] if not stock.get() and selections.get(choice.get()) else ['disabled'])
        if items:
            selector.configure(state='readonly', values=[
                f'{i+1}. {c.variable[1:]}  ·  {c.key}' for i, c in enumerate(items)])
            selector.current(min(selection_index.get(choice.get(), 0), len(items)-1))
            show_setting()

    def render():
        nonlocal image, message
        label = choice.get()
        has_mod = browser.has_mod(label)
        vanilla = preferred_stock or not has_mod
        stock.set(vanilla)
        mod_button.state(['!disabled'] if has_mod else ['disabled'])
        if not all_button.instate(['disabled']):
            check_button.state(['!disabled'] if has_mod else ['disabled'])
        previews.cancel()
        image = None
        message = 'Loading outfit…'
        note = browser.model(label).get('preview_note', '') if vanilla else ''
        heading.set(browser.model_id(label) + ('  ·  ' + note if note else ''))
        bind_options(())
        status.set('Reading the selected assets…')
        fit_image()
        try:
            degrees = yaw.get()
            if not -360 <= degrees <= 360:
                raise ValueError
        except (tk.TclError, ValueError):
            message = 'Use a yaw between −360° and 360°.'
            status.set('')
            fit_image()
            return
        ticket = previews.submit(label, stock=vanilla, yaw=degrees,
                                 options={} if vanilla else dict(selections.get(label, {})))

        def ready():
            nonlocal image, message
            if previews.ticket is not ticket:
                return
            if not ticket.done():
                root.after(20, ready)
                return
            try:
                png, info = previews.take(ticket)
                with Image.open(BytesIO(png)) as rendered:
                    image = rendered.copy()
                message = ''
                bind_options(info['controls'])
                timing = 'Cached' if info['cache_hit'] else 'Rendered'
                status.set(f"{timing} in {info['render_ms']:.0f} ms   ·   {info['draws']} draws, "
                           f"{info['stock_draws']} stock   ·   Offline preview")
            except Exception as error:
                image = None
                message = str(error) or type(error).__name__
                status.set('Preview unavailable. Select another outfit or reset the mod options.')
            fit_image()
        root.after(10, ready)

    message = ''
    model_counts = Counter(map(browser.model_id, browser.labels))
    query.trace_add('write', filter_models)
    filter_models()
    roster.bind('<<ListboxSelect>>', lambda _: select(roster.curselection()[0]) if roster.curselection() else None)
    selector.bind('<<ComboboxSelected>>', show_setting)
    setting.bind('<<ComboboxSelected>>', apply_setting)
    picture.bind('<Configure>', fit_image)
    search.bind('<Return>', lambda _: select(0))
    root.bind('<Control-f>', lambda _: (search.focus_set(), search.selection_range(0, 'end')))
    root.bind('<grave>', toggle)
    for key, delta in (('<Prior>', -1), ('<Next>', 1)):
        for widget in (root, roster):
            widget.bind(key, lambda _, d=delta: step(d))
    check_button = ttk.Button(checks, text='Check mod', command=check)
    check_button.pack(side='left', expand=True, fill='x')
    all_button = ttk.Button(checks, text='Check all mods', command=lambda: check(True))
    all_button.pack(side='left', expand=True, fill='x')
    root.deiconify()
    root.after(20, render)
    try:
        root.mainloop()
    finally:
        previews.close()
        pool.shutdown(wait=True)

if __name__ == '__main__':
    main()

