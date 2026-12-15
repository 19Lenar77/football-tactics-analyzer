import matplotlib.patches as patches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns


def draw_pitch_lines(ax):
  """Рисует разметку футбольного поля 105x68 м без тяжелых сторонних библиотек."""
  ax.set_xlim(0, 105)
  ax.set_ylim(0, 68)
  ax.set_facecolor("#1e2124")
  rect = patches.Rectangle((0, 0), 105, 68, linewidth=1.5, edgecolor="#c7d5cc", facecolor="none")
  ax.add_patch(rect)
  ax.plot([52.5, 52.5], [0, 68], color="#c7d5cc", linewidth=1.2)
  center_circle = patches.Circle((52.5, 34), 9.15, linewidth=1.2, edgecolor="#c7d5cc", facecolor="none")
  ax.add_patch(center_circle)
  ax.add_patch(patches.Rectangle((0, 13.84), 16.5, 40.32, linewidth=1.2, edgecolor="#c7d5cc", facecolor="none"))
  ax.add_patch(patches.Rectangle((88.5, 13.84), 16.5, 40.32, linewidth=1.2, edgecolor="#c7d5cc", facecolor="none"))
  ax.set_xticks([])
  ax.set_yticks([])


def get_zone_matrix(df_sub):
  """Строит нормированную матрицу плотности 6x4 на поле 105x68 м."""
  hist, _, _ = np.histogram2d(
      df_sub["field_x"], df_sub["field_y"], bins=[6, 4], range=[[0, 105], [0, 68]]
  )
  norm = np.linalg.norm(hist)
  return hist / norm if norm > 0 else hist


def compare_teams(csv_base, team_base, csv_overlay, team_overlay):
  """Сравнивает две команды по позициям, выдает Excel-таблицу и тепловые карты наложения."""
  cols = ["object_type", "team", "position", "field_x", "field_y"]
  df1 = pd.read_csv(csv_base, sep=";", usecols=cols)
  df2 = pd.read_csv(csv_overlay, sep=";", usecols=cols)

  p1 = df1[(df1["object_type"] == "player") & (df1["team"] == team_base)]
  p2 = df2[(df2["object_type"] == "player") & (df2["team"] == team_overlay)]

  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  report = []

  fig, axes = plt.subplots(2, 5, figsize=(18, 7), facecolor="#1e2124")
  axes = axes.flatten()

  for idx, pos in enumerate(positions):
    ax = axes[idx]
    draw_pitch_lines(ax)
    sub1 = p1[p1["position"] == pos]
    sub2 = p2[p2["position"] == pos]

    if len(sub1) > 5 and len(sub2) > 5:
      m1 = get_zone_matrix(sub1)
      m2 = get_zone_matrix(sub2)
      similarity = round(float(np.sum(m1 * m2)) * 100, 1)

      sns.kdeplot(x=sub1["field_x"], y=sub1["field_y"], fill=True, cmap="Reds", alpha=0.55, thresh=0.1, ax=ax)
      sns.kdeplot(x=sub2["field_x"], y=sub2["field_y"], fill=False, cmap="Blues", linewidths=1.5, thresh=0.1, ax=ax)
    else:
      similarity = 0.0

    report.append({
        "Position": pos,
        "Similarity_Percent": similarity,
        "Base_Avg_X": round(sub1["field_x"].mean(), 1) if len(sub1) else 0,
        "Overlay_Avg_X": round(sub2["field_x"].mean(), 1) if len(sub2) else 0,
    })
    ax.set_title(f"{pos} | Схожесть: {similarity}%", color="white", fontsize=10, fontweight="bold")

  plt.suptitle(
      f"Наложение стилей: {team_base} (красный) vs {team_overlay} (синий контур)",
      color="white",
      fontsize=14,
  )
  plt.tight_layout()
  plt.savefig("tactical_overlay.png", dpi=150, facecolor="#1e2124")
  plt.close("all")

  res_df = pd.DataFrame(report)
  res_df.to_csv("similarity_report.csv", index=False, sep=";")
  res_df.to_excel("similarity_report.xls", index=False, engine="xlwt")
  print("Готово! Сохранены similarity_report.csv, similarity_report.xls и tactical_overlay.png")


if __name__ == "__main__":
  # Пример вызова на домашнем ПК после скачивания CSV из Colab:
  # compare_teams("match1_tracking.csv", "Team_A", "match2_tracking.csv", "Team_B")
  pass
