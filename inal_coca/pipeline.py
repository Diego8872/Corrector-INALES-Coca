"""Orquesta el control completo: PD + documentos -> filas de resultado."""
import re

from .compare import comparar, norm_id
from .config import TIPOS
from .extract import elegir_material, extraer
from .listado import buscar_material, cargar_listado, prefijos_hs, sugerir_materiales
from .pd_parser import parse_pd
from .readers import read_doc

_IDS = {"factura": ["invoice_number"], "transporte": ["transport_doc_number"], "coa": ["lot"], "packing": []}
# campos "identificadores" que deben aparecer literalmente en el texto del documento (anti-alucinación)


def _no_aparecen(datos: dict, texto: str, claves: list) -> list:
    t = norm_id(texto)
    return [c for c in claves if datos.get(c) and norm_id(datos[c]) not in t]


def _leer(clave: str, data: bytes, proveedor):
    """Lee y extrae un documento. Devuelve (datos, texto, método). Un fallo no frena el resto del control."""
    doc = read_doc(data, posicional=True)
    datos = extraer(clave, doc, proveedor)
    if not doc.scanned:
        datos["_no_encontrado"] = _no_aparecen(datos, doc.text, _IDS[clave])
    return datos, doc.text, doc.metodo


def _lista(x) -> list:
    if not x:
        return []
    return [x] if isinstance(x, (bytes, bytearray)) else list(x)


def _unir(partes: list, numero_pd=None):
    """Combina varios archivos del mismo tipo de documento: el primer dato no vacío gana, las listas se suman.
    Para facturas, va primero el archivo cuyo número coincide con el del PD."""
    if numero_pd:
        partes = sorted(partes, key=lambda p: norm_id(p[0].get("invoice_number")) != norm_id(numero_pd))
    ok = [p for p in partes if "_error" not in p[0]]
    if not ok:
        return partes[0][0], "", partes[0][2]
    datos, no_enc = {}, []
    for d, _, _ in ok:
        for k, v in d.items():
            if k.startswith("_"):
                continue
            if isinstance(v, list):
                datos[k] = (datos.get(k) or []) + [x for x in v if x not in (datos.get(k) or [])]
            elif v not in (None, "") and datos.get(k) in (None, ""):
                datos[k] = v
                if k in (d.get("_no_encontrado") or []):
                    no_enc.append(k)
    datos["_no_encontrado"] = no_enc
    if len(ok) > 1:
        datos["_archivos"] = len(ok)
    return datos, "\n\n".join(t for _, t, _ in ok), " + ".join(m for _, _, m in ok)


def validar(tipo: str, archivos: dict, proveedor, progreso=None) -> dict:
    """archivos: {'pd','listado'} obligatorios; 'factura','transporte','packing' opcionales (bytes);
    'coa' = bytes o lista de bytes (un COA por lote). -> dict con filas y datos leídos."""
    avance = progreso or (lambda *_: None)
    avance("Leyendo el PD…")
    pd = parse_pd(archivos["pd"])

    docs, textos, lecturas = {}, {}, {}
    for clave, etiqueta in (("factura", "la factura"), ("transporte", "el BL/guía/CRT"), ("packing", "el packing list")):
        files = _lista(archivos.get(clave))
        if not files:
            docs[clave] = {"_error": "no se subió el archivo"}
            continue
        partes = []
        for n, data in enumerate(files, 1):
            avance(f"Leyendo {etiqueta}" + (f" ({n} de {len(files)})…" if len(files) > 1 else "…"))
            try:
                partes.append(_leer(clave, data, proveedor))
            except Exception as e:
                partes.append(({"_error": str(e)}, "", "error"))
        docs[clave], textos[clave], lecturas[clave] = _unir(partes, pd["campos"].get("factura") if clave == "factura" else None)

    coa_files = _lista(archivos.get("coa"))
    docs["coas"] = []
    for n, data in enumerate(coa_files, 1):
        avance(f"Leyendo COA {n} de {len(coa_files)}…")
        try:
            datos, texto, metodo = _leer("coa", data, proveedor)
            textos[f"coa{n}"], lecturas[f"coa{n}"] = texto, metodo
        except Exception as e:
            datos = {"_error": str(e)}
        docs["coas"].append(datos)
    if not docs["coas"]:
        docs["coas"] = [{"_error": "no se subió el archivo"}]

    avance("Buscando el material en el listado…")
    listado = cargar_listado(archivos["listado"])
    cod = re.sub(r"\D", "", str(docs["factura"].get("item_code") or ""))
    metodo = "código"
    material = (cod, listado[cod]) if cod in listado else buscar_material(listado, *textos.values())
    if not material[0]:
        # el código de la factura suele ser el del proveedor: se busca por descripción y posición arancelaria
        hs = prefijos_hs(*textos.values())
        producto = " / ".join(str(x) for x in (docs["factura"].get("description"), docs["coas"][0].get("product")) if x)
        cand = sugerir_materiales(listado, producto, hs)
        if cand:
            try:
                avance("Eligiendo el material en el listado…")
                material, metodo = elegir_material(cand, producto, hs, proveedor), "descripción/arancel"
            except Exception:
                material = (None, None)
    material = (*material, metodo)

    filas = comparar(tipo, pd, docs, material)
    return {"tipo": TIPOS[tipo].nombre, "pd_numero": pd["numero"], "filas": filas, "pd": pd,
            "docs": {k: v for k, v in docs.items() if k != "coas"} | {f"coa{n}": c for n, c in enumerate(docs["coas"], 1)},
            "lecturas": lecturas, "avisos": pd["avisos"], "material": material[0], "material_metodo": material[2]}
