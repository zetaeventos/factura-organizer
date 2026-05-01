# -*- coding: utf-8 -*-
import sys, io, os
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    os.environ["PYTHONIOENCODING"] = "utf-8"

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import json
import os
import shutil
import threading
import re
from pathlib import Path
from datetime import datetime
import pdfplumber
import anthropic

CONFIG_FILE = "config.json"

# ── Helpers ──────────────────────────────────────────────────────────────────

def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"inbox": "", "folders": {}, "api_key": ""}

def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def extract_text_from_pdf(path):
    text = ""
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                t = page.extract_text()
                if t:
                    text += t + "\n"
    except Exception:
        pass

    # fallback OCR for scanned PDFs
    if len(text.strip()) < 50:
        try:
            import pytesseract
            from pdf2image import convert_from_path
            images = convert_from_path(path)
            for img in images:
                text += pytesseract.image_to_string(img, lang="spa") + "\n"
        except Exception:
            pass

    # Normalize encoding
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    return text.strip()

def call_claude(api_key, text):
    client = anthropic.Anthropic(api_key=api_key)
    prompt = f"""Eres un asistente que extrae información de facturas españolas.
Dado el siguiente texto de una factura, extrae:
1. El nombre del proveedor (empresa emisora de la factura, no el cliente)
2. La fecha de la factura en formato MM-YYYY

Responde ÚNICAMENTE con un JSON con este formato exacto, sin markdown ni explicaciones:
{{"proveedor": "NombreProveedor", "fecha": "MM-YYYY", "confianza": "alta|media|baja"}}

- confianza "alta": encontraste proveedor Y fecha claramente
- confianza "media": uno de los dos es ambiguo
- confianza "baja": no encontraste alguno o hay dudas serias

Texto de la factura:
{text[:3000]}"""

    safe_prompt = prompt.encode("ascii", errors="replace").decode("ascii")
    message = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=200,
        messages=[{"role": "user", "content": safe_prompt}]
    )
    raw = message.content[0].text.strip()
    # strip possible markdown fences
    raw = re.sub(r"```json|```", "", raw).strip()
    return json.loads(raw)

def sanitize_name(name):
    """Remove characters not valid in Windows filenames."""
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = name.strip(". ")
    return name or "Desconocido"

def build_filename(fecha, proveedor):
    return f"{fecha}-{sanitize_name(proveedor)}.pdf"

# ── Main App ──────────────────────────────────────────────────────────────────

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Organizador de Facturas")
        self.geometry("900x650")
        self.resizable(True, True)
        self.configure(bg="#f0f0f0")

        self.cfg = load_config()
        self.pending_review = []   # list of dicts for dubious files
        self.log_lines = []

        self._build_ui()

    # ── UI ───────────────────────────────────────────────────────────────────

    def _build_ui(self):
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=10)

        self.tab_config = ttk.Frame(nb)
        self.tab_process = ttk.Frame(nb)
        self.tab_review = ttk.Frame(nb)
        self.tab_log = ttk.Frame(nb)

        nb.add(self.tab_config, text="⚙ Configuración")
        nb.add(self.tab_process, text="▶ Procesar")
        nb.add(self.tab_review, text="⚠ Revisión")
        nb.add(self.tab_log, text="📋 Log")

        self._build_config_tab()
        self._build_process_tab()
        self._build_review_tab()
        self._build_log_tab()

    # ── Config tab ───────────────────────────────────────────────────────────

    def _build_config_tab(self):
        f = self.tab_config
        pad = {"padx": 10, "pady": 6}

        # API key
        tk.Label(f, text="Claude API Key:", font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w", **pad)
        self.var_api = tk.StringVar(value=self.cfg.get("api_key", ""))
        tk.Entry(f, textvariable=self.var_api, width=55, show="*").grid(row=0, column=1, columnspan=2, sticky="ew", **pad)

        # Inbox folder
        tk.Label(f, text="Carpeta de entrada:", font=("Segoe UI", 10, "bold")).grid(row=1, column=0, sticky="w", **pad)
        self.var_inbox = tk.StringVar(value=self.cfg.get("inbox", ""))
        tk.Entry(f, textvariable=self.var_inbox, width=45).grid(row=1, column=1, sticky="ew", **pad)
        tk.Button(f, text="Elegir…", command=self._pick_inbox).grid(row=1, column=2, **pad)

        # Folder mapping
        tk.Label(f, text="Carpetas destino (MM-YYYY → ruta):", font=("Segoe UI", 10, "bold")).grid(
            row=2, column=0, columnspan=3, sticky="w", **pad)

        frame_map = tk.Frame(f, bd=1, relief="sunken", bg="white")
        frame_map.grid(row=3, column=0, columnspan=3, sticky="nsew", padx=10, pady=4)
        f.rowconfigure(3, weight=1)
        f.columnconfigure(1, weight=1)

        # scrollable list
        self.map_canvas = tk.Canvas(frame_map, bg="white")
        sb = ttk.Scrollbar(frame_map, orient="vertical", command=self.map_canvas.yview)
        self.map_frame = tk.Frame(self.map_canvas, bg="white")
        self.map_canvas.create_window((0, 0), window=self.map_frame, anchor="nw")
        self.map_canvas.configure(yscrollcommand=sb.set)
        self.map_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.map_frame.bind("<Configure>", lambda e: self.map_canvas.configure(
            scrollregion=self.map_canvas.bbox("all")))

        self.folder_rows = []
        for key, val in self.cfg.get("folders", {}).items():
            self._add_folder_row(key, val)

        btn_frame = tk.Frame(f)
        btn_frame.grid(row=4, column=0, columnspan=3, pady=6)
        tk.Button(btn_frame, text="+ Añadir mes", command=lambda: self._add_folder_row()).pack(side="left", padx=4)
        tk.Button(btn_frame, text="💾 Guardar configuración", bg="#4CAF50", fg="white",
                  command=self._save_config_ui).pack(side="left", padx=4)

    def _add_folder_row(self, key="", val=""):
        row_idx = len(self.folder_rows)
        f = self.map_frame

        var_key = tk.StringVar(value=key)
        var_val = tk.StringVar(value=val)

        lbl = tk.Label(f, text="Mes (MM-YYYY):", bg="white")
        lbl.grid(row=row_idx, column=0, padx=4, pady=2, sticky="w")
        e_key = tk.Entry(f, textvariable=var_key, width=10)
        e_key.grid(row=row_idx, column=1, padx=4, pady=2)
        e_val = tk.Entry(f, textvariable=var_val, width=40)
        e_val.grid(row=row_idx, column=2, padx=4, pady=2)

        def pick(vv=var_val):
            d = filedialog.askdirectory()
            if d:
                vv.set(d)

        tk.Button(f, text="…", command=pick).grid(row=row_idx, column=3, padx=2)

        def remove(idx=row_idx):
            self.folder_rows[idx] = None
            lbl.destroy(); e_key.destroy(); e_val.destroy()

        tk.Button(f, text="✕", fg="red", command=remove).grid(row=row_idx, column=4, padx=2)

        self.folder_rows.append((var_key, var_val))

    def _pick_inbox(self):
        d = filedialog.askdirectory()
        if d:
            self.var_inbox.set(d)

    def _save_config_ui(self):
        folders = {}
        for item in self.folder_rows:
            if item is None:
                continue
            k, v = item[0].get().strip(), item[1].get().strip()
            if k and v:
                folders[k] = v

        self.cfg["api_key"] = self.var_api.get().strip()
        self.cfg["inbox"] = self.var_inbox.get().strip()
        self.cfg["folders"] = folders
        save_config(self.cfg)
        messagebox.showinfo("Guardado", "Configuración guardada correctamente.")

    # ── Process tab ──────────────────────────────────────────────────────────

    def _build_process_tab(self):
        f = self.tab_process
        f.columnconfigure(0, weight=1)

        tk.Label(f, text="Procesar facturas de la carpeta de entrada",
                 font=("Segoe UI", 12, "bold")).pack(pady=12)

        info = ("1. Configura la carpeta de entrada y las carpetas destino en la pestaña ⚙ Configuración.\n"
                "2. Pulsa el botón para procesar todos los PDFs nuevos.\n"
                "3. Los casos dudosos aparecerán en la pestaña ⚠ Revisión para que los corrijas antes de mover.")
        tk.Label(f, text=info, justify="left", wraplength=700, bg="#fffde7",
                 relief="flat", padx=10, pady=8).pack(fill="x", padx=20)

        self.btn_process = tk.Button(f, text="▶  Procesar PDFs", font=("Segoe UI", 11, "bold"),
                                     bg="#1976D2", fg="white", padx=20, pady=8,
                                     command=self._start_processing)
        self.btn_process.pack(pady=16)

        self.progress_var = tk.StringVar(value="")
        tk.Label(f, textvariable=self.progress_var, font=("Segoe UI", 9)).pack()

        self.progress_bar = ttk.Progressbar(f, mode="determinate", length=500)
        self.progress_bar.pack(pady=6)

    def _start_processing(self):
        # reload config from disk in case user saved recently
        self.cfg = load_config()

        api_key = self.cfg.get("api_key", "").strip()
        inbox = self.cfg.get("inbox", "").strip()

        if not api_key:
            messagebox.showerror("Error", "Introduce tu API Key de Claude en Configuración.")
            return
        if not inbox or not os.path.isdir(inbox):
            messagebox.showerror("Error", "La carpeta de entrada no existe o no está configurada.")
            return

        pdfs = list(Path(inbox).glob("*.pdf"))
        if not pdfs:
            messagebox.showinfo("Sin archivos", "No hay PDFs en la carpeta de entrada.")
            return

        self.btn_process.config(state="disabled")
        self.pending_review.clear()
        self.progress_bar["maximum"] = len(pdfs)
        self.progress_bar["value"] = 0

        threading.Thread(target=self._process_files, args=(pdfs, api_key), daemon=True).start()

    def _process_files(self, pdfs, api_key):
        folders = self.cfg.get("folders", {})
        moved_ok = 0
        errors = 0

        for i, pdf_path in enumerate(pdfs):
            self.progress_var.set(f"Procesando {i+1}/{len(pdfs)}: {pdf_path.name}")
            self.progress_bar["value"] = i + 1
            self.update_idletasks()

            reasons = []

            try:
                text = extract_text_from_pdf(str(pdf_path))
                if not text:
                    reasons.append("No se pudo extraer texto del PDF")
                    result = {"proveedor": "", "fecha": "", "confianza": "baja"}
                else:
                    result = call_claude(api_key, text)
            except Exception as e:
                reasons.append(f"Error al procesar: {e}")
                result = {"proveedor": "", "fecha": "", "confianza": "baja"}

            proveedor = result.get("proveedor", "").strip()
            fecha = result.get("fecha", "").strip()
            confianza = result.get("confianza", "baja")

            # Validate fecha format
            if not re.match(r"^\d{2}-\d{4}$", fecha):
                reasons.append(f"Fecha con formato inesperado: '{fecha}'")
                confianza = "baja"

            # Check if destination folder exists
            dest_dir = folders.get(fecha, "")
            if not dest_dir or not os.path.isdir(dest_dir):
                reasons.append(f"Carpeta destino no configurada para '{fecha}'")

            if not proveedor:
                reasons.append("No se identificó el proveedor")

            is_dubious = confianza in ("media", "baja") or bool(reasons)

            if is_dubious:
                self.pending_review.append({
                    "path": str(pdf_path),
                    "original_name": pdf_path.name,
                    "proveedor": proveedor,
                    "fecha": fecha,
                    "dest_dir": dest_dir,
                    "reasons": reasons,
                })
                msg = f"[REVISIÓN] {pdf_path.name} → {proveedor} / {fecha} | {'; '.join(reasons)}"
                errors += 1
            else:
                new_name = build_filename(fecha, proveedor)
                dest_path = Path(dest_dir) / new_name
                # avoid overwrite
                counter = 1
                while dest_path.exists():
                    stem = f"{fecha}-{sanitize_name(proveedor)}-{counter}"
                    dest_path = Path(dest_dir) / f"{stem}.pdf"
                    counter += 1
                try:
                    shutil.move(str(pdf_path), str(dest_path))
                    msg = f"[OK] {pdf_path.name} → {dest_path}"
                    moved_ok += 1
                except Exception as e:
                    msg = f"[ERROR mover] {pdf_path.name}: {e}"
                    errors += 1

            self.log_lines.append(msg)

        self.progress_var.set(f"✅ Completado: {moved_ok} movidos, {errors} para revisión/error.")
        self.btn_process.config(state="normal")
        self._refresh_review_tab()
        self._refresh_log_tab()
        self._write_log_file()

        if self.pending_review:
            messagebox.showwarning("Revisión necesaria",
                                   f"{len(self.pending_review)} facturas necesitan revisión.\n"
                                   "Ve a la pestaña ⚠ Revisión.")

    # ── Review tab ───────────────────────────────────────────────────────────

    def _build_review_tab(self):
        f = self.tab_review
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)

        tk.Label(f, text="Facturas que necesitan revisión manual",
                 font=("Segoe UI", 11, "bold")).grid(row=0, column=0, pady=8, padx=10, sticky="w")

        # Scrollable container
        container = tk.Frame(f)
        container.grid(row=1, column=0, sticky="nsew", padx=10, pady=4)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(0, weight=1)

        self.review_canvas = tk.Canvas(container)
        sb = ttk.Scrollbar(container, orient="vertical", command=self.review_canvas.yview)
        self.review_inner = tk.Frame(self.review_canvas)
        self.review_canvas.create_window((0, 0), window=self.review_inner, anchor="nw")
        self.review_canvas.configure(yscrollcommand=sb.set)
        self.review_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.review_inner.bind("<Configure>", lambda e: self.review_canvas.configure(
            scrollregion=self.review_canvas.bbox("all")))

        tk.Button(f, text="✅ Confirmar y mover todos los revisados",
                  bg="#4CAF50", fg="white", font=("Segoe UI", 10, "bold"),
                  command=self._confirm_all_review).grid(row=2, column=0, pady=8)

        self.review_widgets = []

    def _refresh_review_tab(self):
        for w in self.review_inner.winfo_children():
            w.destroy()
        self.review_widgets = []

        if not self.pending_review:
            tk.Label(self.review_inner, text="No hay facturas pendientes de revisión. ✅",
                     fg="green").pack(pady=20)
            return

        for idx, item in enumerate(self.pending_review):
            self._build_review_row(idx, item)

    def _build_review_row(self, idx, item):
        folders = self.cfg.get("folders", {})
        f = tk.LabelFrame(self.review_inner, text=f"  {item['original_name']}  ",
                          font=("Segoe UI", 9, "bold"), padx=8, pady=6, relief="groove")
        f.pack(fill="x", padx=6, pady=4)

        # Reasons
        if item["reasons"]:
            tk.Label(f, text="⚠ " + " | ".join(item["reasons"]), fg="#b71c1c",
                     font=("Segoe UI", 8)).grid(row=0, column=0, columnspan=4, sticky="w")

        # Proveedor
        tk.Label(f, text="Proveedor:").grid(row=1, column=0, sticky="w", pady=2)
        var_prov = tk.StringVar(value=item["proveedor"])
        tk.Entry(f, textvariable=var_prov, width=30).grid(row=1, column=1, sticky="ew", padx=4)

        # Fecha
        tk.Label(f, text="Fecha (MM-YYYY):").grid(row=1, column=2, sticky="w", padx=(12, 0))
        var_fecha = tk.StringVar(value=item["fecha"])
        tk.Entry(f, textvariable=var_fecha, width=10).grid(row=1, column=3, sticky="w", padx=4)

        # Destination folder
        tk.Label(f, text="Carpeta destino:").grid(row=2, column=0, sticky="w", pady=2)
        folder_options = list(folders.keys()) or ["(sin carpetas configuradas)"]
        var_folder_key = tk.StringVar(value=item["fecha"] if item["fecha"] in folders else "")
        combo = ttk.Combobox(f, values=folder_options, textvariable=var_folder_key, width=12, state="readonly")
        combo.grid(row=2, column=1, sticky="w", padx=4)

        var_custom_dir = tk.StringVar(value=item["dest_dir"])
        tk.Entry(f, textvariable=var_custom_dir, width=35).grid(row=2, column=2, columnspan=2, sticky="ew", padx=4)

        def pick_dir(vv=var_custom_dir):
            d = filedialog.askdirectory()
            if d:
                vv.set(d)

        tk.Button(f, text="…", command=pick_dir).grid(row=2, column=4, padx=2)

        def on_combo_change(*_, vv=var_custom_dir, ck=var_folder_key):
            key = ck.get()
            if key in folders:
                vv.set(folders[key])
        combo.bind("<<ComboboxSelected>>", on_combo_change)

        # skip checkbox
        var_skip = tk.BooleanVar(value=False)
        tk.Checkbutton(f, text="Omitir este archivo", variable=var_skip, fg="#555").grid(
            row=3, column=0, columnspan=2, sticky="w")

        f.columnconfigure(1, weight=1)
        f.columnconfigure(2, weight=1)

        self.review_widgets.append({
            "item": item,
            "var_prov": var_prov,
            "var_fecha": var_fecha,
            "var_dir": var_custom_dir,
            "var_skip": var_skip,
        })

    def _confirm_all_review(self):
        if not self.review_widgets:
            messagebox.showinfo("Sin revisiones", "No hay facturas para revisar.")
            return

        moved = 0
        skipped = 0
        errors = []

        for w in self.review_widgets:
            if w["var_skip"].get():
                skipped += 1
                continue

            proveedor = w["var_prov"].get().strip()
            fecha = w["var_fecha"].get().strip()
            dest_dir = w["var_dir"].get().strip()
            src = w["item"]["path"]

            if not proveedor or not fecha or not dest_dir:
                errors.append(f"{w['item']['original_name']}: faltan datos.")
                continue
            if not os.path.isdir(dest_dir):
                errors.append(f"{w['item']['original_name']}: la carpeta destino no existe.")
                continue

            new_name = build_filename(fecha, proveedor)
            dest_path = Path(dest_dir) / new_name
            counter = 1
            while dest_path.exists():
                dest_path = Path(dest_dir) / f"{fecha}-{sanitize_name(proveedor)}-{counter}.pdf"
                counter += 1

            try:
                shutil.move(src, str(dest_path))
                self.log_lines.append(f"[REVISADO] {Path(src).name} → {dest_path}")
                moved += 1
            except Exception as e:
                errors.append(f"{Path(src).name}: {e}")

        self.pending_review.clear()
        self._refresh_review_tab()
        self._refresh_log_tab()
        self._write_log_file()

        msg = f"✅ {moved} facturas movidas."
        if skipped:
            msg += f"\n⏭ {skipped} omitidas."
        if errors:
            msg += "\n\n❌ Errores:\n" + "\n".join(errors)
        messagebox.showinfo("Resultado", msg)

    # ── Log tab ───────────────────────────────────────────────────────────────

    def _build_log_tab(self):
        f = self.tab_log
        f.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)

        self.log_text = tk.Text(f, font=("Consolas", 9), state="disabled", bg="#1e1e1e", fg="#d4d4d4")
        sb = ttk.Scrollbar(f, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=(10, 0), pady=10)
        sb.grid(row=0, column=1, sticky="ns", pady=10)

        tk.Button(f, text="🗑 Limpiar log en pantalla", command=self._clear_log).grid(
            row=1, column=0, pady=4)

    def _refresh_log_tab(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        for line in self.log_lines:
            color_tag = "ok" if "[OK]" in line else ("rev" if "[REVISIÓN]" in line or "[REVISADO]" in line else "err")
            self.log_text.insert("end", line + "\n", color_tag)
        self.log_text.tag_config("ok", foreground="#4EC9B0")
        self.log_text.tag_config("rev", foreground="#FFD700")
        self.log_text.tag_config("err", foreground="#F44747")
        self.log_text.config(state="disabled")
        self.log_text.see("end")

    def _clear_log(self):
        self.log_lines.clear()
        self._refresh_log_tab()

    def _write_log_file(self):
        log_path = "facturas_log.txt"
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as lf:
            lf.write(f"\n=== Sesión {timestamp} ===\n")
            for line in self.log_lines:
                lf.write(line + "\n")

# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = App()
    app.mainloop()
