"""Choose a prepared mod and render it without entering machine-specific paths."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import json
import sys
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from time import perf_counter
from math import ceil

from PIL import Image, ImageTk
from server import ClipCatalog, ClipSession, MeshViewer
from switcher import LatestPreview, Switcher


def layer_name(variable):
    return {'$ev_draw_top':'Hide top', '$ev_draw_waist':'Hide belt',
            '$ev_draw_boots':'Hide boots', '$ev_draw_gloves':'Hide gloves',
            '$ev_draw_stocking':'Hide legwear'}.get(variable,variable[1:])


def region_labels(controls):
    names = {'bust': 'Breasts', 'glutes': 'Ass'}
    keys = [control.variable for control in controls]
    if 'legs' in keys and 'glutes' not in keys:
        names['hips'] = 'Hips & Ass'
    return [names.get(key, key.replace('_', ' ').title()) for key in keys]


class ClipWindow:
    def __init__(self, parent, manifest, catalog=None, model=None):
        self.window = tk.Toplevel(parent)
        self.window.title('ZZZ animations')
        self.local_key = self.local_clip = self.outfit_viewer = None
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.catalog = catalog or ClipCatalog(None, manifest)
        self.session = ClipSession(manifest)
        self.manifest = manifest
        self.ticket = None
        self.request_id = 0
        self.photos = {}
        self.clip_name = ''
        self.closed = False
        self.play_start = None
        self.playback_timer = None
        self.count = 0
        self.fps = 0
        from motion_panel import ArchivePicker
        self.picker = ArchivePicker(self.window, self.open_manifest, model, Path(__file__).resolve().parent)
        chooser = ttk.Frame(self.window, padding=(8, 8, 8, 0))
        chooser.pack(fill='x')
        ttk.Label(chooser, text='Prepared clip').pack(side='left', padx=(0, 6))
        self.selector = ttk.Combobox(chooser, state='readonly', postcommand=self.refresh)
        self.selector.pack(side='left', fill='x', expand=True)
        self.selector.bind('<<ComboboxSelected>>', self.select_prepared)
        ttk.Button(chooser, text='Open file…', command=self.choose).pack(side='left', padx=(6, 0))
        bar = ttk.Frame(self.window, padding=8)
        bar.pack(fill='x')
        self.play = ttk.Button(bar, text='Play', command=self.toggle, state='disabled')
        self.play.pack(side='left', padx=8)
        ttk.Label(bar, text='Frame').pack(side='left')
        self.frame = tk.StringVar(value='0', master=self.window)
        self.spin = ttk.Spinbox(bar, from_=0, to=0, width=5, textvariable=self.frame,
                                command=self.select_frame, state='disabled')
        self.spin.pack(side='left', padx=4)
        self.spin.bind('<Return>', self.select_frame)
        self.range = ttk.Label(bar)
        self.range.pack(side='left')
        self.picture = ttk.Label(self.window, anchor='center')
        self.picture.pack(fill='both', expand=True)
        self.note = ttk.Label(self.window, wraplength=510, padding=8)
        self.note.pack(fill='x')
        self.window.geometry('680x745' if self.picker.library else '540x620')
        self.refresh()
        if self.picker.library is not None and not manifest:
            self.note.configure(text='Choose a game clip and select Load clip. First use prepares local files. '
                                     'Prepared clips are also available below the search box.')
        elif self.entries:
            self.selector.current(0)
            self.select_prepared()
        else:
            self.note.configure(text='Open a prepared clip manifest to preview its frames.')

    def refresh(self):
        self.entries = list(self.catalog.entries())
        default_label = self.catalog.DEFAULT if 'Default clip' in self.entries else 'Default clip'
        self.selector.configure(values=[default_label if key == self.catalog.DEFAULT else key for key in self.entries])

    def select_prepared(self, *_):
        index = self.selector.current()
        if 0 <= index < len(self.entries):
            try:
                manifest = self.catalog.manifest(self.entries[index])
            except ValueError as error:
                self.note.configure(text=str(error))
                return
            self.open_manifest(manifest)

    def choose(self):
        filename = filedialog.askopenfilename(parent=self.window, title='Open a prepared clip manifest',
                                              filetypes=[('Clip manifest', '*.json')])
        if filename:
            chosen = Path(filename)
            self.selector.set(f'{chosen.parent.name} / {chosen.name}')
            self.open_manifest(chosen)

    def open_manifest(self, manifest):
        self.pause()
        self.manifest = manifest
        if isinstance(manifest, tuple):
            self.selector.set('')
        self.photos.clear()
        self.pool.submit(self.release_clip)
        self.count = 0
        self.frame.set('0')
        self.range.configure(text='')
        self.spin.state(['disabled'])
        self.play.state(['disabled'])
        self.picture.configure(image='')
        self.picture.image = None
        self.request(0)

    def pause(self):
        self.play_start = None
        if self.playback_timer is not None:
            self.playback_timer.timeEndPeriod(1)
            self.playback_timer = None
        self.play.configure(text='Play')

    def select_frame(self, *_):
        self.pause()
        try:
            frame = int(self.frame.get())
            if not 0 <= frame < self.count:
                raise ValueError
        except ValueError:
            self.note.configure(text=f'Enter a frame from 0 to {self.count - 1}.')
            return
        self.request(frame)

    def toggle(self):
        if self.play_start is not None:
            self.pause()
            return
        try:
            frame = int(self.frame.get())
            if not 0 <= frame < self.count:
                raise ValueError
        except ValueError:
            self.select_frame()
            return
        if sys.platform == 'win32':
            import ctypes
            timer = ctypes.windll.winmm
            if timer.timeBeginPeriod(1) == 0:
                self.playback_timer = timer
        self.play_start = perf_counter() - frame / self.fps
        self.play.configure(text='Pause')
        self.request(frame, tick=frame)

    def release_clip(self):
        self.session.close()
        if self.local_clip is not None:
            self.local_clip.close()
            self.local_clip = None
            self.local_key = None
        if self.outfit_viewer is not None:
            self.outfit_viewer.release_body_device()
            self.outfit_viewer = None

    def sample(self, manifest, frame):
        if isinstance(manifest, tuple) and manifest[0] == 'local':
            if self.local_clip is None or self.local_key != manifest:
                self.release_clip()
                outfit = manifest[2]
                if outfit is None:
                    self.local_clip = self.picker.library.open(manifest[1])
                else:
                    from motion_outfit import OutfitPreview
                    from render import Renderer
                    label, _, options, (mods_dir, stock_dir) = outfit
                    self.outfit_viewer = MeshViewer(mods_dir, stock_dir=stock_dir, single_render=True)
                    self.outfit_viewer.renderer = Renderer()
                    self.local_clip = self.picker.library.open(manifest[1], renderer=self.outfit_viewer.renderer)
                    try:
                        self.local_clip = OutfitPreview(self.local_clip, Switcher(self.outfit_viewer), label, options)
                    except Exception:
                        self.release_clip()
                        raise
                self.local_key = manifest
            clip = self.local_clip
        else:
            self.session.select(manifest)
            clip = self.session.load()
        image, _ = clip.render(frame=frame, size=512, yaw=12, as_image=True)
        return image, clip.name, clip.frame_count, clip.fps

    def request(self, frame, *, tick=None):
        if self.ticket is not None:
            self.ticket.cancel()
            self.ticket = None
        self.request_id += 1
        request_id = self.request_id
        def display(photo):
            self.picture.image = photo
            self.picture.configure(image=photo)
            self.note.configure(text=f'{self.clip_name}   ·   {self.fps:g} fps   ·   {frame / self.fps:.3f} s')
            if self.play_start is not None and tick is not None:
                def advance():
                    if self.closed or self.request_id != request_id or self.play_start is None:
                        return
                    next_tick = max(tick + 1, int((perf_counter() - self.play_start) * self.fps))
                    following = next_tick % self.count
                    self.frame.set(str(following))
                    self.request(following, tick=next_tick)
                deadline = self.play_start + (tick + 1) / self.fps
                self.window.after(max(0, ceil(1000 * (deadline - perf_counter()))), advance)

        if frame in self.photos:
            display(self.photos[frame])
            return
        if self.count == 0:
            if isinstance(self.manifest, tuple):
                self.note.configure(text='Reading the local archive and preparing the model. First load may take a minute.')
            else:
                self.note.configure(text='Loading clip.')
        ticket = self.ticket = self.pool.submit(self.sample, self.manifest, frame)

        def ready():
            if self.closed or self.ticket is not ticket:
                return
            if not ticket.done():
                self.window.after(4 if tick is not None else 12, ready)
                return
            try:
                image, self.clip_name, self.count, self.fps = ticket.result()
                photo = ImageTk.PhotoImage(image, master=self.window)
                if self.count * image.width * image.height * 4 <= 48 * 1024**2:
                    self.photos[frame] = photo
                self.spin.configure(to=self.count - 1, state='normal')
                self.range.configure(text=f' / {self.count - 1}')
                self.play.state(['!disabled'] if self.count > 1 and self.fps > 0 else ['disabled'])
                display(photo)
            except Exception as error:
                self.pause()
                self.note.configure(text=str(error) or type(error).__name__)
                return
        self.window.after(5, ready)

    def close(self):
        if self.closed:
            return
        self.pause()
        self.closed = True
        self.photos.clear()
        if self.ticket is not None:
            self.ticket.cancel()
        self.pool.submit(self.release_clip)
        self.pool.shutdown(wait=False)
        self.window.destroy()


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
    parser.add_argument('--clip-manifest', type=Path, help='Open the selected offline clip')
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
        viewer = MeshViewer(assets.resolve(), stock_dir=cache.resolve(), single_render=True,
                            clip_manifest=args.clip_manifest)
        viewer.menu_faces = True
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
    clip_window = None

    def open_clip():
        nonlocal clip_window
        if clip_window is None or clip_window.closed:
            clip_window = ClipWindow(root, args.clip_manifest, viewer.clips, browser.model_id(choice.get()))
        else:
            clip_window.picker.select(browser.model_id(choice.get()))
            clip_window.window.lift()
        profile = choice.get()
        clip_window.picker.set_outfit(None if stock.get() else profile, browser.model_id(profile),
                                      selections.get(profile, {}), (viewer.directory, viewer.stock_dir))
    ttk.Button(panel, text='Animations…', command=open_clip).grid(row=7, column=0, sticky='ew', pady=(6, 0))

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
    body_bar = ttk.Frame(controls)
    body_bar.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(8, 0))
    body_bar.columnconfigure(2, weight=1)
    ttk.Label(body_bar, text='Body').grid(row=0, column=0, padx=(0, 8))
    region = ttk.Combobox(body_bar, width=15, state='readonly')
    region.grid(row=0, column=1)
    amount = tk.DoubleVar(value=50)
    scale = ttk.Scale(body_bar, from_=0, to=100, variable=amount)
    scale.grid(row=0, column=2, sticky='ew', padx=8)
    percent = ttk.Label(body_bar, width=6, anchor='e')
    percent.grid(row=0, column=3)
    amount.trace_add('write', lambda *_: percent.configure(text=f'{amount.get():.0f}%'))
    body_bar.grid_remove()
    camera = ttk.Frame(controls)
    camera.grid(row=2, column=0, columnspan=4, sticky='ew', pady=(8, 0))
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
    active_body = ()
    selection_index, body_index = {}, {}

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

    def show_region(*_):
        if active_body and 0 <= region.current() < len(active_body):
            index = body_index[choice.get()] = region.current()
            channel = active_body[index]
            amount.set(selections.get(choice.get(), {}).get(channel.id, channel.default) * 100)

    def apply_region(*_):
        if not active_body or not 0 <= region.current() < len(active_body):
            return
        channel = active_body[region.current()]
        state = selections.setdefault(choice.get(), {})
        selected = round(amount.get()) / 100
        if selected == channel.default:
            state.pop(channel.id, None)
        else:
            state[channel.id] = selected
        render(keep_image=True)

    region.bind('<<ComboboxSelected>>', show_region)
    scale.bind('<ButtonRelease-1>', apply_region)
    scale.bind('<KeyRelease>', apply_region)

    def bind_options(items):
        nonlocal active_controls, active_body
        active_body = tuple(c for c in items if c.source == 'body')
        if active_body:
            region.configure(values=region_labels(active_body))
            region.current(min(body_index.get(choice.get(), 0), len(active_body)-1))
            show_region()
            body_bar.grid()
        else:
            body_bar.grid_remove()
        items = active_controls = tuple(c for c in items if c.source != 'body')
        setting.set('')
        setting.configure(state='disabled')
        selector.configure(state='disabled', values=[])
        selector.set('Stock outfit' if stock.get() else 'No static cycles')
        reset.state(['!disabled'] if not stock.get() and selections.get(choice.get()) else ['disabled'])
        if items:
            selector.configure(state='readonly', values=[
                f'{i+1}. {layer_name(c.variable)}  ·  {c.key}' for i, c in enumerate(items)])
            selector.current(min(selection_index.get(choice.get(), 0), len(items)-1))
            show_setting()

    def render(*, keep_image=False):
        nonlocal image, message
        label = choice.get()
        has_mod = browser.has_mod(label)
        vanilla = preferred_stock or not has_mod
        stock.set(vanilla)
        mod_button.state(['!disabled'] if has_mod else ['disabled'])
        if not all_button.instate(['disabled']):
            check_button.state(['!disabled'] if has_mod else ['disabled'])
        previews.cancel()
        if not keep_image:
            image = None
            message = 'Loading outfit…'
        note = browser.model(label).get('preview_note', '') if vanilla else ''
        heading.set(browser.model_id(label) + ('  ·  ' + note if note else ''))
        if not keep_image:
            bind_options(())
        status.set('Updating body geometry.' if keep_image else 'Reading the selected assets…')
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
        ticket = previews.submit(label, stock=vanilla, yaw=degrees, as_image=True,
                                 options={} if vanilla else dict(selections.get(label, {})))

        def ready():
            nonlocal image, message
            if previews.ticket is not ticket:
                return
            if not ticket.done():
                root.after(5, ready)
                return
            try:
                image, info = previews.take(ticket)
                message = ''
                bind_options(info['controls'])
                timing = 'Cached' if info['cache_hit'] else 'Rendered'
                status.set(f"{timing} in {info['render_ms']:.0f} ms   ·   {info['draws']} draws, "
                           f"{info['stock_draws']} stock   ·   Offline preview")
            except Exception as error:
                image = None
                message = str(error) or type(error).__name__
                if selections.get(label) and not vanilla:
                    reset.state(['!disabled'])
                status.set('Preview unavailable. Select another outfit or reset the mod options.')
            fit_image()
        root.after(5, ready)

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
    if args.clip_manifest:
        root.after(30, open_clip)
    try:
        root.mainloop()
    finally:
        if clip_window is not None and not clip_window.closed:
            # The parent can close while the clip's worker is sampling a frame.
            try:
                clip_window.close()
            except tk.TclError:
                pass
        previews.close()
        pool.shutdown(wait=True)

if __name__ == '__main__':
    main()
