"""Genera el Excel de resultado: Campo / PD / Documento fuente / Resultado."""
import io
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from .compare import ERROR, OK

_ESTILO = {  # estado: (texto inicial, color de relleno, color de letra)
    OK: ("✅ Coincide", "C6EFCE", "006100"),
    ERROR: ("❌ No coincide", "FFC7CE", "9C0006"),
    "revisar": ("⚠️ Revisar", "FFEB9C", "7F6000"),
}


def texto_resultado(f) -> str:
    base = _ESTILO[f.estado][0]
    if f.estado == OK:
        return f"{base} – {f.detalle}" if f.detalle else base
    return f"{base}: {f.detalle}" if f.detalle else base


def _hoja_control(wb, ws, res):
    borde = Border(*(Side(style="thin", color="BFBFBF"),) * 4)
    ws.append(["Campo", "PD", "Documento fuente", "Resultado"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3864")
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = borde
    for f in res["filas"]:
        ws.append([f.campo, f.pd or "—", f.fuente or "—", texto_resultado(f)])
        _, relleno, letra = _ESTILO[f.estado]
        celda = ws.cell(ws.max_row, 4)
        celda.fill = PatternFill("solid", fgColor=relleno)
        celda.font = Font(bold=True, color=letra)
        for c in ws[ws.max_row]:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            c.border = borde
    for col, ancho in zip("ABCD", (38, 42, 52, 60)):
        ws.column_dimensions[col].width = ancho
    ws.freeze_panes = "A2"


def _nombre_hoja(res, usados, n) -> str:
    base = re.sub(r"[\\/*?:\[\]]", "-", str(res.get("pd_numero") or f"PD {n}"))[:28]
    nombre, k = base, 2
    while nombre in usados:
        nombre, k = f"{base[:26]}-{k}", k + 1
    usados.add(nombre)
    return nombre


def generar_excel(resultados) -> bytes:
    """Un resultado (dict) o varios (lista, uno por PD): una hoja de control por PD y una hoja Resumen."""
    lista = [resultados] if isinstance(resultados, dict) else list(resultados)
    wb = Workbook()
    usados = set()
    for n, res in enumerate(lista, 1):
        ws = wb.active if n == 1 else wb.create_sheet()
        ws.title = f"Control {res['tipo']}"[:31] if len(lista) == 1 else _nombre_hoja(res, usados, n)
        _hoja_control(wb, ws, res)

    r = wb.create_sheet("Resumen")
    cnt = lambda res, e: sum(1 for f in res["filas"] if f.estado == e)
    if len(lista) == 1:
        res = lista[0]
        for fila in (["Tipo de control", res["tipo"]], ["PD", res["pd_numero"] or "—"],
                     ["Material del listado", (f"{res['material']} (por {res.get('material_metodo')})" if res.get("material") else "no encontrado")],
                     ["✅ Coinciden", cnt(res, OK)], ["❌ No coinciden", cnt(res, ERROR)], ["⚠️ A revisar", cnt(res, "revisar")]):
            r.append(fila)
    else:
        r.append(["PD", "Material del listado", "✅ Coinciden", "❌ No coinciden", "⚠️ A revisar"])
        for res in lista:
            r.append([res["pd_numero"] or "—", res.get("material") or "no encontrado",
                      cnt(res, OK), cnt(res, ERROR), cnt(res, "revisar")])
        for c in r[1]:
            c.font = Font(bold=True)
    r.append([])
    r.append(["Lectura de documentos", ""])
    base = next((x for x in lista if x.get("lecturas")), lista[0])
    for k, v in base["lecturas"].items():
        r.append([k, v])
    for res in lista:
        for a in res["avisos"]:
            r.append([f"Aviso {res['pd_numero']}" if len(lista) > 1 else "Aviso", a])
    r.column_dimensions["A"].width = 30
    r.column_dimensions["B"].width = 60
    for col in "CDE":
        r.column_dimensions[col].width = 16
    if len(lista) == 1:
        for row in r.iter_rows(min_col=1, max_col=1):
            row[0].font = Font(bold=True)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
