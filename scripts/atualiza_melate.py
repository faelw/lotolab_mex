"""
LotoLab Mex — coleta dos resultados oficiais (Lotería Nacional / Pronósticos).

Saídas (pasta data/):
  • historico_mexico.json e resumo_tela_principal.json  → MESMO formato de antes
    (Melate, Revancha, Revanchita), lido pelo app como sempre.
  • modulos/<id>.json  → um arquivo compacto por jogo novo (módulos separados):
      melate_retro, chispazo, tris, gana_gato
    Formato:
      {"id": "chispazo", "updated": "2026-12-20T12:00:00Z", "count": 12444,
       "draws": [[concurso, "AAAA-MM-DD", [números], adicional|null, bolsa|null, multiplicador|null], ...]}
    Mais recente primeiro. Tris: os números são dígitos 0–9 na ordem sorteada.
    Gana Gato: as 8 casas do tabuleiro (F1..F8), cada uma com uma figura de 1 a 5.
  • modulos/resumo_modulos.json → último sorteio de cada módulo (leve, para o Início).
"""
import csv
import io
import json
import os
from datetime import datetime, timezone

import requests

DATA_DIR = "data"
MOD_DIR = os.path.join(DATA_DIR, "modulos")
HISTORICO_FILE = os.path.join(DATA_DIR, "historico_mexico.json")
RESUMO_FILE = os.path.join(DATA_DIR, "resumo_tela_principal.json")
RESUMO_MODULOS_FILE = os.path.join(MOD_DIR, "resumo_modulos.json")

BASE = "https://www.loterianacional.gob.mx/Documentos/Historicos/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

# Jogos que o app já usa (formato antigo, não mexer).
GAMES_CONFIG = {
    "MELATE": {"url": BASE + "Melate.csv", "has_bonus": True, "date_index": 10, "bolsa_index": 9},
    "REVANCHA": {"url": BASE + "Revancha.csv", "has_bonus": False, "date_index": 9, "bolsa_index": 8},
    "REVANCHITA": {"url": BASE + "Revanchita.csv", "has_bonus": False, "date_index": 9, "bolsa_index": 8},
}

# Módulos novos. Índices conferidos nos cabeçalhos oficiais (dez/2026):
#   Melate-Retro.csv: NPRODUCTO,CONCURSO,F1..F7,BOLSA,FECHA
#   Chispazo.csv:     CONCURSO,R1..R5,FECHA            (sem NPRODUCTO!)
#   Tris.csv:         NPRODUCTO,CONCURSO,R1..R5,FECHA,Multiplicador
#   GanaGato.csv:     NPRODUCTO,CONCURSO,F1..F8,BOLSA,FECHA
MODULES = {
    "melate_retro": {
        "url": BASE + "Melate-Retro.csv", "header": "CONCURSO",
        "contest": 1, "values": (2, 8), "extra": 8, "bolsa": 9, "date": 10, "mult": None,
        "min": 1, "max": 39, "count": 6, "distinct": True,
    },
    "chispazo": {
        "url": BASE + "Chispazo.csv", "header": "CONCURSO",
        "contest": 0, "values": (1, 6), "extra": None, "bolsa": None, "date": 6, "mult": None,
        "min": 1, "max": 28, "count": 5, "distinct": True,
    },
    "tris": {
        "url": BASE + "Tris.csv", "header": "CONCURSO",
        "contest": 1, "values": (2, 7), "extra": None, "bolsa": None, "date": 7, "mult": 8,
        "min": 0, "max": 9, "count": 5, "distinct": False,
    },
    "gana_gato": {
        "url": BASE + "GanaGato.csv", "header": "CONCURSO",
        "contest": 1, "values": (2, 10), "extra": None, "bolsa": 10, "date": 11, "mult": None,
        "min": 1, "max": 5, "count": 8, "distinct": False,
    },
}


def baixar_texto(url):
    r = requests.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.content.decode("utf-8-sig", errors="replace")


def data_iso(bruta):
    bruta = (bruta or "").strip()
    if "/" in bruta:
        p = bruta.split("/")
        if len(p) == 3:
            return f"{p[2]}-{p[1].zfill(2)}-{p[0].zfill(2)}"
    return bruta


def formatar_moeda(valor_str):
    try:
        valor_float = float(valor_str)
        return f"{valor_float:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return "0,00"


def inteiro(txt):
    try:
        return int(float(str(txt).strip()))
    except (TypeError, ValueError):
        return None


# ── Jogos antigos (formato que o app já lê) ──────────────────────────────────
def coletar_jogos_atuais():
    banco = {}
    for nome, cfg in GAMES_CONFIG.items():
        try:
            texto = baixar_texto(cfg["url"])
        except Exception as e:
            print(f" [!] {nome}: erro ao baixar ({e})")
            continue
        resultados = []
        leitor = csv.reader(io.StringIO(texto))
        next(leitor, None)
        for linha in leitor:
            if not linha or len(linha) < 8:
                continue
            concurso = str(linha[1]).strip()
            if not concurso.isdigit():
                continue
            bolas = [str(x).strip().zfill(2) for x in linha[2:8]]
            bonus = [str(linha[8]).strip().zfill(2)] if cfg["has_bonus"] and len(linha) > 8 else []
            ib, idt = cfg["bolsa_index"], cfg["date_index"]
            resultados.append({
                "drawNumber": concurso,
                "drawDate": data_iso(linha[idt]) if len(linha) > idt else "",
                "balls": bolas,
                "bonusBalls": bonus,
                "prizeValue": str(linha[ib]).strip() if len(linha) > ib else "0",
            })
        resultados.sort(key=lambda x: int(x["drawNumber"]), reverse=True)
        banco[nome] = resultados
        print(f" [✓] {nome}: {len(resultados)} sorteos")
    return banco


def salvar_jogos_atuais(banco):
    if not banco:
        return
    with open(HISTORICO_FILE, "w", encoding="utf-8") as f:
        json.dump(banco, f, indent=4, ensure_ascii=False)
    resumo = {}
    for nome, lista in banco.items():
        resumo[nome] = [
            {
                "drawNumber": d["drawNumber"],
                "drawDate": d["drawDate"],
                "balls": d["balls"],
                "bonusBalls": d["bonusBalls"],
                "prizeValue": d["prizeValue"],
                "prizeFormatted": f"${formatar_moeda(d['prizeValue'])}",
            }
            for d in lista[:10]
        ]
    with open(RESUMO_FILE, "w", encoding="utf-8") as f:
        json.dump(resumo, f, indent=4, ensure_ascii=False)
    print(f" [✓] {HISTORICO_FILE} e {RESUMO_FILE} atualizados")


# ── Módulos novos ────────────────────────────────────────────────────────────
def linha_valida(valores, cfg):
    if len(valores) != cfg["count"] or any(v is None for v in valores):
        return False
    if any(v < cfg["min"] or v > cfg["max"] for v in valores):
        return False
    if cfg["distinct"] and len(set(valores)) != len(valores):
        return False
    return True


def coletar_modulo(mod_id, cfg):
    texto = baixar_texto(cfg["url"])
    leitor = csv.reader(io.StringIO(texto))
    draws, ignoradas, antiguas = {}, 0, 0
    for linha in leitor:
        if not linha:
            continue
        if any(c.strip().upper() == cfg["header"] for c in linha):
            continue  # cabeçalho
        ic = cfg["contest"]
        if len(linha) <= ic:
            ignoradas += 1
            continue
        concurso = inteiro(linha[ic])
        a, b = cfg["values"]
        if concurso is None or len(linha) < b:
            ignoradas += 1
            continue
        valores = [inteiro(x) for x in linha[a:b]]
        if not linha_valida(valores, cfg):
            # Tris antigo (até ~2002) tinha 4 cifras: R5 vem vazio. Fica fora do
            # módulo (as análises são por posição em 5 cifras), mas não é erro.
            if mod_id == "tris" and valores[:4] and all(v is not None for v in valores[:4]) and valores[4] is None:
                antiguas += 1
            else:
                ignoradas += 1
            continue
        extra = inteiro(linha[cfg["extra"]]) if cfg["extra"] is not None and len(linha) > cfg["extra"] else None
        bolsa = inteiro(linha[cfg["bolsa"]]) if cfg["bolsa"] is not None and len(linha) > cfg["bolsa"] else None
        fecha = data_iso(linha[cfg["date"]]) if len(linha) > cfg["date"] else ""
        mult = None
        if cfg["mult"] is not None and len(linha) > cfg["mult"]:
            m = linha[cfg["mult"]].strip().upper()
            mult = None if m in ("", "NO", "0") else m
        draws[concurso] = [concurso, fecha, valores, extra, bolsa, mult]
    lista = [draws[k] for k in sorted(draws, reverse=True)]
    extra = f", {antiguas} del formato antiguo de 4 cifras (no se usan)" if antiguas else ""
    print(f" [✓] {mod_id}: {len(lista)} sorteos ({ignoradas} líneas inválidas{extra})")
    return lista


def salvar_modulos():
    os.makedirs(MOD_DIR, exist_ok=True)
    agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    resumo = {"updated": agora}
    for mod_id, cfg in MODULES.items():
        try:
            lista = coletar_modulo(mod_id, cfg)
        except Exception as e:
            print(f" [!] {mod_id}: {e} — mantengo el archivo anterior")
            continue
        if not lista:
            print(f" [!] {mod_id}: ningún sorteo válido — mantengo el archivo anterior")
            continue
        destino = os.path.join(MOD_DIR, f"{mod_id}.json")
        with open(destino, "w", encoding="utf-8") as f:
            # Compacto (sem indentação): o Tris tem dezenas de milhares de sorteios.
            json.dump({"id": mod_id, "updated": agora, "count": len(lista), "draws": lista}, f,
                      ensure_ascii=False, separators=(",", ":"))
        resumo[mod_id] = lista[:10]
    with open(RESUMO_MODULOS_FILE, "w", encoding="utf-8") as f:
        json.dump(resumo, f, ensure_ascii=False, separators=(",", ":"))
    print(f" [✓] {RESUMO_MODULOS_FILE} atualizado")


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    print("=== Melate / Revancha / Revanchita ===")
    salvar_jogos_atuais(coletar_jogos_atuais())
    print("\n=== Módulos: Melate Retro, Chispazo, Tris, Gana Gato ===")
    salvar_modulos()
    print("\n🚀 Datos actualizados desde la fuente oficial.")
