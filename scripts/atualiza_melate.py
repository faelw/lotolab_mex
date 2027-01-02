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
  • premios.json → premiação por faixa (ganhadores e valor) dos sorteios recentes.

Duas fontes, ambas oficiais: os CSV históricos (completos e com a bolsa, mas só
atualizam na manhã seguinte) e as páginas /<Jogo>/Resultados (últimos 15 sorteios
e premiação). Quando os dois têm o sorteio, vale o CSV.

Uso: python scripts/atualiza_melate.py [--solo-paginas]
  --solo-paginas: não baixa os CSV (rodada leve, para repetir à noite).
Código de saída: 0 = tudo em dia; 3 = ainda falta algum sorteio de hoje.
"""
import csv
import io
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import requests

DATA_DIR = "data"
MOD_DIR = os.path.join(DATA_DIR, "modulos")
HISTORICO_FILE = os.path.join(DATA_DIR, "historico_mexico.json")
RESUMO_FILE = os.path.join(DATA_DIR, "resumo_tela_principal.json")
RESUMO_MODULOS_FILE = os.path.join(MOD_DIR, "resumo_modulos.json")

PREMIOS_FILE = os.path.join(DATA_DIR, "premios.json")
SOLO_PAGINAS = "--solo-paginas" in sys.argv
PREMIOS_MAX = 400  # sorteios por jogo guardados em premios.json

SITE = "https://www.loterianacional.gob.mx/"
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


def ler_json(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return padrao


def gravar(caminho, obj, **kw):
    """Grava só se o conteúdo mudou (evita commit de megabytes sem novidade)."""
    novo = json.dumps(obj, ensure_ascii=False, **kw)
    try:
        with open(caminho, encoding="utf-8") as f:
            if f.read() == novo:
                return False
    except OSError:
        pass
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(novo)
    return True


# ── Páginas oficiais de resultados ───────────────────────────────────────────
class _Tabelas(HTMLParser):
    """Extrai [(título anterior à tabela, [[células], ...]), ...]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tabelas, self._titulo, self._buf_titulo = [], "", None
        self._linhas = self._linha = self._cel = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._linhas = []
        elif self._linhas is not None and tag == "tr":
            self._fecha_linha()
            self._linha = []
        elif self._linhas is not None and tag in ("td", "th"):
            self._fecha_celula()
            if self._linha is None:
                self._linha = []
            self._cel = []
        elif tag == "br" and self._cel is not None:
            self._cel.append(" ")
        elif self._linhas is None and tag in ("h1", "h2", "h3"):
            self._buf_titulo = []

    def _fecha_celula(self):
        if self._cel is not None:
            self._linha.append(" ".join("".join(self._cel).split()))
            self._cel = None

    def _fecha_linha(self):
        self._fecha_celula()
        if self._linha:
            self._linhas.append(self._linha)
        self._linha = None

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._linhas is not None:
            self._fecha_celula()
        elif tag == "tr" and self._linhas is not None:
            self._fecha_linha()
        elif tag == "table" and self._linhas is not None:
            self._fecha_linha()
            self.tabelas.append((self._titulo, self._linhas))
            self._linhas = None
        elif tag in ("h1", "h2", "h3") and self._buf_titulo is not None:
            self._titulo = " ".join("".join(self._buf_titulo).split())
            self._buf_titulo = None

    def handle_data(self, data):
        if self._cel is not None:
            # Espaço entre blocos (<p>, <div>) para "4312" não colar em "Fecha".
            self._cel.append(data + " ")
        elif self._buf_titulo is not None:
            self._buf_titulo.append(data)


def _dinheiro(txt):
    t = re.sub(r"[^0-9.]", "", txt or "")
    try:
        return round(float(t), 2)
    except ValueError:
        return None


def _conta(txt):
    t = re.sub(r"[^0-9]", "", txt or "")
    return int(t) if t else None


def ler_pagina(html):
    """Devolve {"sorteos": {título: [[concurso, fecha, [números], adicional, mult], ...]},
                "premios": {título: [concurso, [[faixa, ganhadores, valor], ...]]}}."""
    p = _Tabelas()
    p.feed(html)
    p.close()
    sorteos, premios = {}, {}
    for titulo, linhas in p.tabelas:
        if not linhas:
            continue
        cab = " ".join(linhas[0])
        m = re.search(r"Sorteo:\s*(\d+)", cab)
        if m:
            faixas = []
            for lin in linhas[1:]:
                # "1er." | "6 números naturales" | "1" | "$65,679,450.96"
                if len(lin) == 4 and re.match(r"^\d+(er|do|to|mo|vo|no)\.?$", lin[0]) and "$" in lin[3]:
                    faixas.append([lin[1], _conta(lin[2]), _dinheiro(lin[3])])
            if faixas:
                premios[titulo] = [int(m.group(1)), faixas]
            continue
        if linhas[0][0].strip().lower() != "sorteo":
            continue
        lista = []
        for lin in linhas[1:]:
            if len(lin) < 3 or not lin[0].isdigit():
                continue
            comb = lin[2]
            extra = None
            if "-" in comb:
                comb, _, ad = comb.partition("-")
                extra = inteiro(ad)
            comb = comb.strip()
            nums = [int(c) for c in comb] if comb.isdigit() else [int(x) for x in re.findall(r"\d+", comb)]
            mult = lin[3].strip().upper() if len(lin) > 3 else None
            lista.append([int(lin[0]), data_iso(lin[1]), nums, extra, "SI" if mult in ("SI", "SÍ") else None])
        sorteos[titulo] = lista
    return {"sorteos": sorteos, "premios": premios}


def baixar_pagina(jogo):
    r = requests.get(f"{SITE}{jogo}/Resultados", headers=HEADERS, timeout=40)
    r.raise_for_status()
    r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
    return ler_pagina(r.text)


def pagina(jogo):
    try:
        return baixar_pagina(jogo)
    except Exception as e:
        print(f" [!] página {jogo}: {e} — sigo solo con el CSV")
        return {"sorteos": {}, "premios": {}}


def conferir_pagina(nome, da_pagina, csv):
    """Compara os últimos 15 da página com o histórico (csv: {concurso: (números, adicional)}).
    Se a página mudar de formato, o aviso aparece aqui em vez de falhar calada."""
    comuns = [x for x in da_pagina if x[0] in csv]
    difer = [x[0] for x in comuns if (list(x[2]), x[3]) != csv[x[0]]]
    if not da_pagina:
        print(f" [!] página {nome}: no encontré sorteos — ¿cambió el formato?")
    elif difer:
        print(f" [!] página {nome}: difiere del CSV en {difer}")
    else:
        print(f" [✓] página {nome}: {len(da_pagina)} sorteos leídos, {len(comuns)} iguales al historial")


def completar_com_pagina(banco, pag):
    """Junta ao banco (Melate/Revancha/Revanchita) os sorteios que só a página tem."""
    for nome, lista in banco.items():
        da_pagina = pag["sorteos"].get(f"Histórico {nome.capitalize()}", [])
        conferir_pagina(nome, da_pagina, {
            int(d["drawNumber"]): ([int(b) for b in d["balls"]], int(d["bonusBalls"][0]) if d["bonusBalls"] else None)
            for d in lista[:30]
        })
        tem = {d["drawNumber"] for d in lista}
        ultimo = max((int(x) for x in tem), default=0)
        for concurso, fecha, nums, extra, _ in sorted(da_pagina):
            ok = len(set(nums)) == 6 and all(1 <= n <= 56 for n in nums)
            # Só em sequência: um buraco estragaria as contas de atraso do app.
            if str(concurso) in tem or concurso != ultimo + 1 or not ok:
                continue
            lista.insert(0, {
                "drawNumber": str(concurso),
                "drawDate": fecha,
                "balls": [str(n).zfill(2) for n in sorted(nums)],
                "bonusBalls": [str(extra).zfill(2)] if extra else [],
                "prizeValue": "",  # a bolsa seguinte só vem no CSV
            })
            ultimo = concurso
            print(f" [+] {nome} {concurso}: llegó por la página oficial, antes que el CSV")


def guardar_premios(premios, chave, pag, titulo=None):
    achado = pag["premios"].get(titulo) if titulo else next(iter(pag["premios"].values()), None)
    if not achado:
        return
    concurso, faixas = achado
    jogo = premios.setdefault(chave, {})
    jogo[str(concurso)] = faixas
    for velho in sorted(jogo, key=int, reverse=True)[PREMIOS_MAX:]:
        del jogo[velho]


# ── Jogos antigos (formato que o app já lê) ──────────────────────────────────
def coletar_jogos_atuais():
    banco = {}
    if SOLO_PAGINAS:
        return banco  # rodar() completa com o arquivo anterior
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


def salvar_jogos_atuais(banco, premios):
    # Um CSV fora do ar não pode apagar o jogo do arquivo: mantém o que havia.
    anterior = ler_json(HISTORICO_FILE, {})
    completo = {nome: banco.get(nome) or anterior.get(nome) for nome in GAMES_CONFIG}
    completo = {k: v for k, v in completo.items() if v}
    if not completo:
        return
    resumo = {}
    for nome, lista in completo.items():
        resumo[nome] = []
        for d in lista[:10]:
            item = {
                "drawNumber": d["drawNumber"],
                "drawDate": d["drawDate"],
                "balls": d["balls"],
                "bonusBalls": d["bonusBalls"],
                "prizeValue": d["prizeValue"],
                "prizeFormatted": f"${formatar_moeda(d['prizeValue'])}" if d["prizeValue"] else "",
            }
            faixas = premios.get(nome, {}).get(d["drawNumber"])
            if faixas:
                item["premiacoes"] = [{"descricao": f[0], "ganhadores": f[1], "valorPremio": f[2]} for f in faixas]
            resumo[nome].append(item)
    gravar(HISTORICO_FILE, completo, indent=4)
    gravar(RESUMO_FILE, resumo, indent=4)
    print(f" [✓] {HISTORICO_FILE} e {RESUMO_FILE} al día")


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


PAGINAS_MODULOS = {
    "melate_retro": "MelateRetro",
    "chispazo": "Chispazo",
    "tris": "Tris",
    "gana_gato": "GanaGato",
}


def completar_modulo(mod_id, cfg, lista, pag):
    """Acrescenta os sorteios que já estão na página e ainda não no CSV."""
    da_pagina = next(iter(pag["sorteos"].values()), [])
    conferir_pagina(mod_id, da_pagina, {d[0]: (d[2], d[3]) for d in lista[:30]})
    ultimo = lista[0][0] if lista else 0
    for concurso, fecha, nums, extra, mult in sorted(da_pagina):
        if concurso != ultimo + 1 or not linha_valida(nums, cfg):
            continue
        lista.insert(0, [concurso, fecha, nums, extra, None, mult])
        ultimo = concurso
        print(f" [+] {mod_id} {concurso}: llegó por la página oficial, antes que el CSV")
    return lista


def salvar_modulos(premios):
    os.makedirs(MOD_DIR, exist_ok=True)
    agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    velho = ler_json(RESUMO_MODULOS_FILE, {})
    resumo = {"updated": agora}
    for mod_id, cfg in MODULES.items():
        destino = os.path.join(MOD_DIR, f"{mod_id}.json")
        anterior = ler_json(destino, {})
        try:
            lista = list(anterior.get("draws") or []) if SOLO_PAGINAS else coletar_modulo(mod_id, cfg)
        except Exception as e:
            print(f" [!] {mod_id}: {e} — uso el archivo anterior")
            lista = anterior.get("draws") or []
        pag = pagina(PAGINAS_MODULOS[mod_id])
        lista = completar_modulo(mod_id, cfg, lista, pag)
        guardar_premios(premios, mod_id, pag)
        if not lista:
            continue
        if anterior.get("draws") != lista:
            # Compacto (sem indentação): o Tris tem dezenas de milhares de sorteios.
            gravar(destino, {"id": mod_id, "updated": agora, "count": len(lista), "draws": lista}, separators=(",", ":"))
        resumo[mod_id] = lista[:10]
    resumo["premios"] = {
        m: {c: premios[m][c] for c in sorted(premios[m], key=int, reverse=True)[:10]} for m in MODULES if premios.get(m)
    }
    if {k: v for k, v in velho.items() if k != "updated"} != {k: v for k, v in resumo.items() if k != "updated"}:
        gravar(RESUMO_MODULOS_FILE, resumo, separators=(",", ":"))
        print(f" [✓] {RESUMO_MODULOS_FILE} actualizado")


# ── Espera do sorteio do dia ─────────────────────────────────────────────────
def falta_sorteo(agora_mx):
    """True se, pelo horário do México, já devia haver um sorteio que não temos."""
    modulos = ler_json(RESUMO_MODULOS_FILE, {})
    melate = ler_json(RESUMO_FILE, {}).get("MELATE", [])
    hoje = agora_mx.date().isoformat()
    dia = agora_mx.weekday()  # segunda = 0
    agenda = {
        "tris": (13, 15, 17, 19, 21),
        "chispazo": (15, 21),
        "melate_retro": (21,) if dia in (1, 5) else (),
        "gana_gato": (21,) if dia in (1, 3, 5) else (),
        "MELATE": (21,) if dia in (2, 4, 6) else (),
    }
    falta = False
    for jogo, horas in agenda.items():
        ja_saiu = sum(1 for h in horas if (agora_mx.hour, agora_mx.minute) >= (h, 15))
        temos = (sum(1 for d in melate if d.get("drawDate") == hoje) if jogo == "MELATE"
                 else sum(1 for d in modulos.get(jogo, []) if d[1] == hoje))
        if temos < ja_saiu:
            print(f" … {jogo}: {temos} de {ja_saiu} sorteos de hoy")
            falta = True
    return falta


def rodar():
    os.makedirs(DATA_DIR, exist_ok=True)
    premios = ler_json(PREMIOS_FILE, {})
    print("=== Melate / Revancha / Revanchita ===")
    banco = coletar_jogos_atuais()
    anterior = ler_json(HISTORICO_FILE, {})
    for nome in GAMES_CONFIG:
        if not banco.get(nome) and anterior.get(nome):
            banco[nome] = anterior[nome]
    pag = pagina("Melate")
    completar_com_pagina(banco, pag)
    for nome in GAMES_CONFIG:
        guardar_premios(premios, nome, pag, titulo=nome.capitalize())
    salvar_jogos_atuais(banco, premios)
    print("\n=== Módulos: Melate Retro, Chispazo, Tris, Gana Gato ===")
    salvar_modulos(premios)
    if premios:
        gravar(PREMIOS_FILE, premios, separators=(",", ":"))


def main():
    rodar()
    agora_mx = datetime.now(timezone.utc) - timedelta(hours=6)
    if falta_sorteo(agora_mx):
        print("\n⏳ Todavía falta algún sorteo de hoy en la fuente oficial.")
        return 3
    print("\n🚀 Datos actualizados desde la fuente oficial.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
