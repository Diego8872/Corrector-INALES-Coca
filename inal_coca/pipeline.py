"""Orquesta el control completo: PD + documentos -> filas de resultado."""
import re

from .compare import ERROR, Fila, comparar, norm_id
from .config import TIPOS
from .extract import elegir_material, extraer
from .listado import buscar_material, cargar_listado, prefijos_hs, sugerir_materiales
from .pd_parser import parse_pd
from .readers import Doc, read_doc

_IDS = {"factura": ["invoice_number"], "transporte": ["transport_doc_number"], "coa": ["lot"], "packing": []}
# campos "identificadores" que deben aparecer literalmente en el texto del documento (anti-alucinación)


def _no_aparecen(datos: dict, texto: str, claves: list) -> list:
    t = norm_id(texto)
    return [c for c in claves if datos.get(c) and norm_id(datos[c]) not in t]


_LOTE_PAG = re.compile(r"(?im)\b(?:batch\s*/\s*lot|batch|lot|lote)\s*(?:no\.?|number|n[°º])?\s*[:#]\s*([A-Z0-9][A-Z0-9\-/.]{3,})")


def _extraer_doc(clave: str, doc, proveedor):
    datos = extraer(clave, doc, proveedor)
    if not doc.scanned:
        datos["_no_encontrado"] = _no_aparecen(datos, doc.text, _IDS[clave])
    return datos, doc.text, doc.metodo


def _leer(clave: str, data: bytes, proveedor):
    """Lee y extrae un documento. Devuelve (datos, texto, método). Un fallo no frena el resto del control."""
    return _extraer_doc(clave, read_doc(data, posicional=True), proveedor)


def _leer_coas(data: bytes, proveedor) -> list:
    """Un archivo de COA = una o varias lecturas. Si el PDF trae un certificado por página, cada uno con un lote
    distinto (el cliente suele mandarlos todos juntos), se lee página por página."""
    doc = read_doc(data, posicional=True)
    if not doc.scanned and not doc.excel and len(doc.pages) > 1:
        lotes = [{norm_id(m) for m in _LOTE_PAG.findall(p)} for p in doc.pages]
        if all(len(l) >= 1 for l in lotes) and len(set().union(*lotes)) >= 2 and all(a.isdisjoint(b) for i, a in enumerate(lotes) for b in lotes[i + 1:]):
            out = []
            for n, pag in enumerate(doc.pages, 1):
                try:
                    out.append(_extraer_doc("coa", Doc(pages=[pag]), proveedor))
                except Exception as e:
                    out.append(({"_error": f"página {n}: {e}"}, "", "error"))
            return out
    return [_extraer_doc("coa", doc, proveedor)]


def _lista(x) -> list:
    if not x:
        return []
    return [x] if isinstance(x, (bytes, bytearray)) else list(x)


def _unir(partes: list, numero_pd=None):
    """Combina varios archivos del mismo tipo de documento: el primer dato no vacío gana, las listas se suman.
    Para facturas, si alguna tiene el número del PD, se usan solo las que coinciden."""
    if numero_pd:
        coinciden = [p for p in partes if norm_id(p[0].get("invoice_number")) == norm_id(numero_pd)]
        partes = coinciden or partes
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


def _leer_soporte(archivos: dict, proveedor, avance) -> dict:
    """Lee UNA vez los documentos de soporte (sirven para todos los PD). -> {clave: [(datos, texto, método), ...]}"""
    soporte = {}
    for clave, etiqueta in (("factura", "la factura"), ("transporte", "el BL/guía/CRT"), ("packing", "el packing list"),
                            ("coa", "el COA")):
        files = _lista(archivos.get(clave))
        partes = []
        for n, data in enumerate(files, 1):
            avance(f"Leyendo {etiqueta}" + (f" ({n} de {len(files)})…" if len(files) > 1 else "…"))
            try:
                partes += _leer_coas(data, proveedor) if clave == "coa" else [_leer(clave, data, proveedor)]
            except Exception as e:
                partes.append(({"_error": str(e)}, "", "error"))
        soporte[clave] = partes
    return soporte


def _validar_pd(tipo: str, pd: dict, soporte: dict, listado: dict, proveedor, avance) -> dict:
    docs, textos, lecturas = {}, {}, {}
    for clave in ("factura", "transporte", "packing"):
        if not soporte[clave]:
            docs[clave] = {"_error": "no se subió el archivo"}
            continue
        docs[clave], textos[clave], lecturas[clave] = _unir(soporte[clave], pd["campos"].get("factura") if clave == "factura" else None)
    docs["coas"] = []
    for n, (datos, texto, metodo) in enumerate(soporte["coa"], 1):
        if "_error" not in datos:
            textos[f"coa{n}"], lecturas[f"coa{n}"] = texto, metodo
        docs["coas"].append(datos)
    if not docs["coas"]:
        docs["coas"] = [{"_error": "no se subió el archivo"}]

    avance("Buscando el material en el listado…")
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


def validar_varios(tipo: str, archivos: dict, proveedor, progreso=None) -> list:
    """Como validar, pero 'pd' puede ser un PDF o una lista de PDFs: cada PD se controla contra los mismos
    documentos de soporte (que se leen una sola vez). -> lista de resultados, uno por PD. Un PD que falla no frena al resto."""
    avance = progreso or (lambda *_: None)
    pds = _lista(archivos["pd"])
    leidos = []
    for n, data in enumerate(pds, 1):
        avance(f"Leyendo el PD{f' {n} de {len(pds)}' if len(pds) > 1 else ''}…")
        try:
            leidos.append(parse_pd(data))
        except Exception as e:
            leidos.append({"_error": str(e)})
    soporte = _leer_soporte(archivos, proveedor, avance)
    avance("Leyendo el listado de importación…")
    listado = cargar_listado(archivos["listado"])
    out = []
    for n, pd in enumerate(leidos, 1):
        if len(pds) > 1:
            avance(f"Controlando el PD {n} de {len(pds)}…")
        if "_error" in pd:
            out.append({"tipo": TIPOS[tipo].nombre, "pd_numero": f"PD {n} (no se pudo leer)", "pd": {}, "docs": {}, "lecturas": {},
                        "avisos": [], "material": None, "material_metodo": None,
                        "filas": [Fila("PD", None, "", ERROR, f"No se pudo leer el PD: {pd['_error']}")]})
            continue
        try:
            out.append(_validar_pd(tipo, pd, soporte, listado, proveedor, avance))
        except Exception as e:
            out.append({"tipo": TIPOS[tipo].nombre, "pd_numero": pd["numero"] or f"PD {n}", "pd": pd, "docs": {}, "lecturas": {},
                        "avisos": [], "material": None, "material_metodo": None,
                        "filas": [Fila("Control", None, "", ERROR, f"No se pudo completar el control: {e}")]})
    return out


def validar(tipo: str, archivos: dict, proveedor, progreso=None) -> dict:
    """archivos: {'pd','listado'} obligatorios; 'factura','transporte','packing','coa' opcionales (bytes o lista de bytes).
    -> dict con filas y datos leídos (del primer PD si se pasan varios; para varios usar validar_varios)."""
    return validar_varios(tipo, archivos, proveedor, progreso)[0]
