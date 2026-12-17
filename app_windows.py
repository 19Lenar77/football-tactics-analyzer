from collections import Counter
from datetime import datetime
import re
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from flashscore_engine import (
    build_match_signature,
    compute_similarity,
    fetch_tracking_for_match,
    parse_flashscore_url,
)
import matplotlib

matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

class TeamBlockWidget(tk.LabelFrame):

  def __init__(self, parent, title, accent_color, status_callback):
    super().__init__(
        parent,
        text=f" {title} ",
        bg="#282b30",
        fg=accent_color,
        font=("Arial", 9, "bold"),
        padx=6,
        pady=4,
    )
    self.status_callback = status_callback
    self.team_name = ""
    self.matches_data = []

    tk.Label(
        self,
        text="Вставьте 3 ссылки с Flashscore (поддерживается любая раскладка):",
        bg="#282b30",
        fg="#dcddde",
        font=("Arial", 8),
    ).pack(anchor="w")

    self.urls_text = tk.Text(
        self,
        height=3,
        width=48,
        bg="#1e2124",
        fg="white",
        insertbackground="white",
        font=("Consolas", 8),
    )
    self.urls_text.pack(fill=tk.X, pady=3)

    # Поддержка Ctrl+V на русской раскладке и меню правой кнопки мыши
    self.urls_text.bind("<Control-Cyrillic_em>", self._paste_text)
    self.urls_text.bind("<Button-3>", self._show_context_menu)

    btn_row = tk.Frame(self, bg="#282b30")
    btn_row.pack(fill=tk.X, pady=2)

    self.btn_load = tk.Button(
        btn_row,
        text="Загрузить матчи по ссылкам",
        bg="#3ba55c",
        fg="white",
        font=("Arial", 8, "bold"),
        command=self.start_load,
    )
    self.btn_load.pack(side=tk.LEFT)

    tk.Button(
        btn_row,
        text="Очистить",
        bg="#4f545c",
        fg="white",
        font=("Arial", 8),
        command=self.clear_all,
    ).pack(side=tk.LEFT, padx=5)

    self.lbl_detected = tk.Label(
        btn_row,
        text="Команда: не определена",
        bg="#282b30",
        fg="#faa61a",
        font=("Arial", 8, "bold"),
    )
    self.lbl_detected.pack(side=tk.RIGHT)

    self.tree = ttk.Treeview(
        self, columns=("team", "date"), show="headings", height=3
    )
    self.tree.heading("team", text="Название команды")
    self.tree.heading("date", text="Дата матча")
    self.tree.column("team", width=220, anchor="w")
    self.tree.column("date", width=110, anchor="center")
    self.tree.pack(fill=tk.X, pady=(4, 2))

  def _paste_text(self, event=None):
    try:
      clip = self.clipboard_get()
      self.urls_text.insert(tk.INSERT, clip)
    except Exception:
      pass
    return "break"

  def _show_context_menu(self, event):
    menu = tk.Menu(self, tearoff=0)
    menu.add_command(label="Вставить", command=self._paste_text)
    menu.add_command(label="Очистить", command=self.clear_all)
    menu.tk_popup(event.x_root, event.y_root)

  def clear_all(self):
    self.urls_text.delete("1.0", tk.END)
    self.team_name = ""
    self.matches_data = []
    self.lbl_detected.config(text="Команда: не определена", fg="#faa61a")
    for item in self.tree.get_children():
      self.tree.delete(item)

  def start_load(self):
    raw = self.urls_text.get("1.0", tk.END).strip()
    # Автоматически разделяем даже если ссылки склеились без переноса строки
    links = re.findall(r"https?://[^\s]+", raw)
    if len(links) != 3:
      messagebox.showwarning(
          "Нужно 3 ссылки",
          f"Вставьте ровно 3 ссылки на матчи с Flashscore (распознано: {len(links)}).",
      )
      return

    self.btn_load.config(state=tk.DISABLED)
    self.status_callback("Анализируем 3 ссылки Flashscore...")
    threading.Thread(target=self._worker, args=(links,), daemon=True).start()

  def _worker(self, links):
    try:
      parsed, all_teams = [], []
      for link in links:
        t1, t2 = parse_flashscore_url(link)
        parsed.append((t1, t2))
        all_teams.extend([t1, t2])

      counts = Counter(all_teams)
      main_team, freq = counts.most_common(1)[0]
      if freq < 2:
        raise ValueError(
            "Не найдена общая команда, повторяющаяся в трех ссылках."
        )

      loaded = []
      for idx, (t1, t2) in enumerate(parsed, 1):
        opp = t2 if t1 == main_team else t1
        self.after(
            0,
            lambda i=idx, m=main_team, o=opp: self.status_callback(
                f"Загружаем матч {i}/3: {m} vs {o}..."
            ),
        )
        df, d_str = fetch_tracking_for_match(main_team, opp)
        sig = build_match_signature(df)
        loaded.append({
            "team": main_team,
            "opponent": opp,
            "date": d_str,
            "df": df,
            "sig": sig,
        })

      self.after(0, lambda: self._on_success(main_team, loaded))
    except Exception as e:
      self.after(0, lambda: self._on_error(str(e)))

  def _on_success(self, main_team, loaded):
    self.team_name = main_team
    self.matches_data = loaded
    self.lbl_detected.config(text=f"Команда: {main_team}", fg="#3ba55c")
    for item in self.tree.get_children():
      self.tree.delete(item)
    for m in loaded:
      self.tree.insert("", tk.END, values=(m["team"], m["date"]))
    self.btn_load.config(state=tk.NORMAL)
    self.status_callback(f"Загружены 3 матча для команды '{main_team}'.")

  def _on_error(self, err_msg):
    self.btn_load.config(state=tk.NORMAL)
    self.status_callback("Ошибка при загрузке.")
    messagebox.showerror("Ошибка", err_msg)


class FootballTacticsApp:

  def __init__(self, root):
    self.root = root
    self.root.title("FOOTBALL TACTICS ANALYZER — Сравнение по 3 матчам")
    self.root.geometry("1220x780")
    self.root.configure(bg="#18191c")
    self.status_var = tk.StringVar(
        value="Готов к работе. Вставьте 3 ссылки Flashscore на вкладке 1."
    )
    self.export_rows = []
    self.pair_lookup = {}
    self._build_ui()

  def _build_ui(self):
    header = tk.Frame(self.root, bg="#202225", pady=8, padx=12)
    header.pack(fill=tk.X)
    tk.Label(
        header,
        text="FOOTBALL TACTICS ANALYZER",
        bg="#202225",
        fg="white",
        font=("Arial", 14, "bold"),
    ).pack(side=tk.LEFT)
    tk.Label(
        header,
        textvariable=self.status_var,
        bg="#202225",
        fg="#faa61a",
        font=("Arial", 9),
    ).pack(side=tk.RIGHT)

    style = ttk.Style()
    style.theme_use("clam")
    self.notebook = ttk.Notebook(self.root)
    self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

    # Вкладка 1
    tab1 = tk.Frame(self.notebook, bg="#1e2124", padx=15, pady=15)
    self.notebook.add(tab1, text=" 1. Основная команда ")
    self.main_block = TeamBlockWidget(
        tab1, "ОСНОВНАЯ КОМАНДА (3 матча)", "#ff6b6b", self.status_var.set
    )
    self.main_block.pack(fill=tk.X, pady=5)

    # Вкладка 2
    tab2 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
    self.notebook.add(tab2, text=" 2. Пять кандидатов ")
    grid_frame = tk.Frame(tab2, bg="#1e2124")
    grid_frame.pack(fill=tk.BOTH, expand=True)
    self.cand_blocks = []
    for i in range(5):
      r, c = divmod(i, 2)
      blk = TeamBlockWidget(
          grid_frame, f"Кандидат {i+1}", "#4dabf7", self.status_var.set
      )
      blk.grid(row=r, column=c, padx=6, pady=4, sticky="nsew")
      self.cand_blocks.append(blk)
    grid_frame.columnconfigure(0, weight=1)
    grid_frame.columnconfigure(1, weight=1)

    # Вкладка 3
    tab3 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
    self.notebook.add(tab3, text=" 3. ТОП-3 и отчет ")

    ctrl_bar = tk.Frame(tab3, bg="#1e2124")
    ctrl_bar.pack(fill=tk.X, pady=(0, 8))

    tk.Button(
        ctrl_bar,
        text="▶ ЗАПУСТИТЬ СРАВНЕНИЕ (ТОП-3)",
        bg="#5865f2",
        fg="white",
        font=("Arial", 10, "bold"),
        padx=14,
        pady=6,
        command=self.run_comparison,
    ).pack(side=tk.LEFT)

    self.btn_export = tk.Button(
        ctrl_bar,
        text="💾 Экспортировать Excel и CSV...",
        bg="#3ba55c",
        fg="white",
        font=("Arial", 9, "bold"),
        padx=12,
        pady=6,
        state=tk.DISABLED,
        command=self.export_results,
    )
    self.btn_export.pack(side=tk.LEFT, padx=10)

    split = tk.PanedWindow(
        tab3, orient=tk.HORIZONTAL, bg="#1e2124", sashwidth=5
    )
    split.pack(fill=tk.BOTH, expand=True)

    left_res = tk.Frame(split, bg="#282b30")
    split.add(left_res, width=650)

    cols = ("main_team", "main_date", "comp_team", "comp_date")
    self.res_tree = ttk.Treeview(
        left_res, columns=cols, show="headings", height=16
    )
    self.res_tree.heading("main_team", text="Основная команда / Схожесть")
    self.res_tree.heading("main_date", text="Дата матча (Осн.)")
    self.res_tree.heading("comp_team", text="Команда сравнения")
    self.res_tree.heading("comp_date", text="Дата матча (Сравн.)")

    self.res_tree.column("main_team", width=210, anchor="w")
    self.res_tree.column("main_date", width=115, anchor="center")
    self.res_tree.column("comp_team", width=190, anchor="w")
    self.res_tree.column("comp_date", width=115, anchor="center")
    self.res_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
    self.res_tree.bind("<<TreeviewSelect>>", self.on_row_select)

    right_res = tk.Frame(split, bg="#1e2124")
    split.add(right_res)

    self.fig, self.ax = plt.subplots(figsize=(5.2, 4.2), facecolor="#1e2124")
    self.canvas = FigureCanvasTkAgg(self.fig, master=right_res)
    self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    self._draw_empty_pitch("Выберите подстроку для просмотра тепловой карты")

  def _draw_empty_pitch(self, title_txt):
    self.ax.clear()
    self.ax.set_xlim(0, 105)
    self.ax.set_ylim(0, 68)
    self.ax.set_facecolor("#24292e")
    self.ax.add_patch(
        patches.Rectangle(
            (0, 0), 105, 68, linewidth=1.3, edgecolor="#c7d5cc", facecolor="none"
        )
    )
    self.ax.plot([52.5, 52.5], [0, 68], color="#c7d5cc", linewidth=1.0)
    self.ax.add_patch(
        patches.Circle(
            (52.5, 34), 9.15, linewidth=1.0, edgecolor="#c7d5cc", facecolor="none"
        )
    )
    self.ax.set_xticks([])
    self.ax.set_yticks([])
    self.ax.set_title(title_txt, color="white", fontsize=9)
    self.canvas.draw()

  def run_comparison(self):
    if len(self.main_block.matches_data) < 3:
      messagebox.showwarning(
          "Нет данных", "Загрузите 3 матча основной команды на вкладке 1!"
      )
      return

    candidate_matches = []
    for blk in self.cand_blocks:
      if blk.matches_data:
        candidate_matches.extend(blk.matches_data)

    if not candidate_matches:
      messagebox.showwarning(
          "Нет кандидатов",
          "Загрузите хотя бы одну команду-кандидата на вкладке 2!",
      )
      return

    for item in self.res_tree.get_children():
      self.res_tree.delete(item)
    self.export_rows = []
    self.pair_lookup = {}

    for m_idx, main_m in enumerate(self.main_block.matches_data, 1):
      parent_id = self.res_tree.insert(
          "",
          tk.END,
          open=True,
          values=(
              f"▶ {main_m['team']} (Матч {m_idx})",
              main_m["date"],
              "— Базовая игра —",
              main_m["date"],
          ),
      )

      scored = [
          (compute_similarity(main_m["sig"], cm["sig"]), cm)
          for cm in candidate_matches
      ]
      scored.sort(key=lambda x: x[0], reverse=True)

      for rank, (pct, cand_m) in enumerate(scored[:3], 1):
        row_id = self.res_tree.insert(
            parent_id,
            tk.END,
            values=(
                f"   ↳ #{rank}: Схожесть {pct}%",
                main_m["date"],
                cand_m["team"],
                cand_m["date"],
            ),
        )
        self.pair_lookup[row_id] = (main_m, cand_m, pct)
        self.export_rows.append({
            "Основная команда": main_m["team"],
            "Дата матча (Основная)": main_m["date"],
            "Команда сравнения": cand_m["team"],
            "Дата матча (Сравнение)": cand_m["date"],
            "Место в ТОП-3": rank,
            "Соответствие (%)": pct,
        })

    self.btn_export.config(state=tk.NORMAL)
    self.status_var.set("Сравнение завершено! Выведены ТОП-3 по каждой игре.")

  def on_row_select(self, event):
    sel = self.res_tree.selection()
    if not sel or sel[0] not in self.pair_lookup:
      return
    main_m, cand_m, pct = self.pair_lookup[sel[0]]
    self._draw_empty_pitch(
        f"{main_m['team']} ({main_m['date']}) vs {cand_m['team']}"
        f" ({cand_m['date']}) | {pct}%"
    )
    df1, df2 = main_m["df"], cand_m["df"]
    if len(df1) > 5:
      sns.kdeplot(
          x=df1["field_x"],
          y=df1["field_y"],
          fill=True,
          cmap="Reds",
          alpha=0.55,
          thresh=0.1,
          ax=self.ax,
      )
    if len(df2) > 5:
      sns.kdeplot(
          x=df2["field_x"],
          y=df2["field_y"],
          fill=False,
          cmap="Blues",
          linewidths=1.5,
          thresh=0.1,
          ax=self.ax,
      )
    self.canvas.draw()

  def export_results(self):
    if not self.export_rows:
      return
    df_out = pd.DataFrame(self.export_rows)
    df_out.to_excel("top3_comparison_report.xlsx", index=False)
    df_out.to_csv("top3_comparison_report.csv", index=False, sep=";")
    messagebox.showinfo(
        "Сохранено",
        "Отчет сохранен в top3_comparison_report.xlsx и"
        " top3_comparison_report.csv!",
    )

if __name__ == "__main__":
  root = tk.Tk()
  app = FootballTacticsApp(root)
  root.mainloop()
