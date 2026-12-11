"""Choose a prepared mod and render it without entering machine-specific paths."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import base64
from io import BytesIO
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from server import MeshViewer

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
    viewer=MeshViewer(assets.resolve(),stock_dir=cache.resolve(),single_render=True)
    models=sorted(viewer.profiles,key=str.casefold)
    if not models:
        messagebox.showerror('ZZMI model viewer','The stock library has no mod profiles.');root.destroy();return
    root.deiconify()
    bar=ttk.Frame(root,padding=8);bar.pack(fill='x')
    choice=ttk.Combobox(bar,values=models,state='readonly',width=54)
    choice.set(args.mod if args.mod in models else models[0]);choice.pack(side='left')
    yaw=tk.DoubleVar(value=12)
    ttk.Label(bar,text='Yaw').pack(side='left',padx=(8,2))
    ttk.Spinbox(bar,from_=-180,to=180,increment=15,textvariable=yaw,width=5).pack(side='left')
    picture=ttk.Label(root);picture.pack(fill='both',expand=True)
    status=tk.StringVar();ttk.Label(root,textvariable=status,padding=6).pack()
    pool=ThreadPoolExecutor(max_workers=1)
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
            check_button.state(['!disabled'])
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
    def render(*_):
        button.state(['disabled']);choice.state(['disabled']);status.set('Rendering…')
        try:angle=yaw.get()
        except tk.TclError:angle=12
        future=pool.submit(viewer.call,{'name':'render_model','arguments':{'mod':choice.get(),'yaw':angle,'pitch':4,'size':700}})
        def ready():
            if not future.done():
                root.after(80,ready);return
            try:
                res=future.result()
                if res.get('isError'):raise ValueError(res['content'][0]['text'])
                image=ImageTk.PhotoImage(Image.open(BytesIO(base64.b64decode(res['content'][1]['data']))))
                picture.configure(image=image);picture.image=image
                info=json.loads(res['content'][0]['text'])
                status.set(f"{info['draws']} draws, including {info['stock_draws']} stock draws")
            except (ValueError,OSError,RuntimeError) as error:
                status.set(str(error))
            button.state(['!disabled']);choice.state(['!disabled','readonly'])
        root.after(80,ready)
    button=ttk.Button(bar,text='Render',command=render);button.pack(side='left',padx=6)
    check_button=ttk.Button(bar,text='Check mod',command=check);check_button.pack(side='left')
    all_button=ttk.Button(bar,text='Check all mods',command=lambda:check(True));all_button.pack(side='left',padx=4)
    choice.bind('<<ComboboxSelected>>',render)
    root.after(20,render)
    try:root.mainloop()
    finally:pool.shutdown(wait=True)
if __name__=='__main__':main()

