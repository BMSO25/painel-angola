#!/usr/bin/env python3
"""Recolhe os indicadores macroeconómicos de Angola e grava data/data.json.

Fontes:
  - BNA  (www.bna.ao)  câmbio USD/AOA e EUR/AOA, taxa BNA, inflação homóloga (dados do INE)
  - INE  (www.ine.gov.ao)  PIB trimestral e PIB não petrolífero (publicação "Contas Nacionais Trimestrais")
  - EIA  (www.eia.gov)  preço semanal do Brent

Cada fonte é tratada à parte: se uma falhar, mantêm-se os valores anteriores dessa fonte.
"""
from __future__ import annotations

import html
import io
import json
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

import requests
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "data.json"
UA = {"User-Agent": "Mozilla/5.0 (painel-angola; actualizacao diaria)"}
BNA = "https://www.bna.ao/service/rest"
INE = "https://www.ine.gov.ao"
EIA_BRENT = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RBRTE&f=W"
TIMEOUT = 60


def get(url, **kw):
    r = requests.get(url, headers=UA, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def bna_list(name, params):
    r = requests.post(f"{BNA}/generic/sharepoint/v2/search", json={"url": name, "parameters": params},
                      headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def num(s: str) -> float:
    return float(s.replace(".", "").replace(",", ".")) if "," in s else float(s)


# ---------------------------------------------------------------- BNA
def cambio(meses=36):
    out = {}
    for moeda in ("usd", "eur"):
        d = get(f"{BNA}/taxas/get/evolucao/taxa", params={"numeromeses": meses, "moeda": moeda}).json()
        serie = sorted({(x["data"], round(float(x["taxa"]), 4)) for x in d["genericResponse"]})
        if len(serie) < 20:
            raise ValueError(f"série {moeda} curta demais")
        out[moeda] = [list(p) for p in serie]
    return out


def inflacao(n=36):
    rows = bna_list("Inflação Homóloga - Nacional",
                    {"$filter": "Visualizar eq 1", "$orderBy": "AnoMes desc", "$top": n})
    serie = {}
    for r in rows:
        if r.get("Idioma", "Português") != "Português":
            continue
        if re.fullmatch(r"\d{4}-\d{2}", str(r.get("AnoMes", ""))) and r.get("Valor") is not None:
            serie[r["AnoMes"]] = round(float(r["Valor"]), 2)
    if len(serie) < 6:
        raise ValueError("inflação: poucos pontos")
    return [[k, v] for k, v in sorted(serie.items())]


def taxa_bna(anterior: dict):
    rows = bna_list("Taxa BNA", {"$filter": "Visualizar eq 1"})
    pt = next(r for r in rows if r.get("Idioma") == "Português")
    taxa = num(pt["Taxa"].replace("%", "").strip())
    data = pt["Modified"][:10]
    hist = [list(h) for h in anterior.get("historico", [])]
    if not hist or hist[-1][1] != taxa:
        hist.append([data, taxa])
    return {"actual": taxa, "data_decisao": hist[-1][0], "historico": hist}


# ---------------------------------------------------------------- EIA
def brent(semanas=156):
    h = get(EIA_BRENT).text
    serie = []
    for m in re.finditer(r"<td class='B6'>(?:&nbsp;)*\s*(\d{4})-\w{3}</td>(.*?)</tr>", h, re.S):
        ano, resto = m.group(1), m.group(2)
        datas = re.findall(r"<td class='B5'>\s*([\d/]*)\s*(?:&nbsp;)*</td>", resto)
        valores = re.findall(r"<td class='B3'>\s*([\d.]*)\s*(?:&nbsp;)*</td>", resto)
        for d, v in zip(datas, valores):
            if d and v:
                mm, dd = d.split("/")
                serie.append([f"{ano}-{mm}-{dd}", float(v)])
    if len(serie) < 50:
        raise ValueError("Brent: poucos pontos")
    return serie[-semanas:]


# ---------------------------------------------------------------- INE (PIB)
ROMANOS = {"I": 1, "II": 2, "III": 3, "IV": 4}


def pib(anterior: dict):
    home = get(INE + "/").text
    m = re.search(r'href="(/publicacoes/detalhes/[^"]+)"[^>]*>\s*Contas Nacionais Trimestrais \(PIB\)\s*,?\s*([^<]*)', home)
    if not m:
        raise ValueError("PIB: publicação não encontrada na página do INE")
    pub_url = INE + m.group(1)
    periodo = html.unescape(re.sub(r"\s+", " ", m.group(2))).replace("(FIR)", "").strip(" ,")
    if anterior.get("publicacao") == pub_url and anterior.get("total"):
        return anterior  # nada de novo
    pub = get(pub_url).text
    pdf = re.search(r'href="(/Arquivos/arquivosCarregados/[^"]+\.pdf)"', pub, re.I)
    if not pdf:
        raise ValueError("PIB: PDF não encontrado")
    pdf_url = INE + pdf.group(1)
    texto = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(get(pdf_url).content)).pages)

    # Quadro 1: últimos 7 trimestres, PIB e PIB não petrolífero
    cab = re.search(r"Descrição\s+((?:\d{4}_[IV]+\s+)+)", texto)
    trims = [f"{t.split('_')[0]}T{ROMANOS[t.split('_')[1]]}" for t in cab.group(1).split()]

    def linha(rotulo):
        mm = re.search(rf"^{rotulo}\s+((?:-?\d+,\d+\s*)+)$", texto, re.M)
        return [num(v) for v in mm.group(1).split()]

    total = dict(zip(trims, linha(r"Variação Homóloga")))
    nao_pet = dict(zip(trims, linha(r"Variação Homóloga do PIB Não Petrolífero")))
    pet = dict(zip(trims, linha(r"Variação Homóloga do PIB Petrolífero")))

    # Quadro 4: série longa da variação homóloga do PIB (última coluna)
    q4 = texto.split("Quadro 4 - Variação Homóloga (%)")[-1].split("Quadro 5")[0]
    ano = None
    for ln in q4.splitlines():
        ln = ln.strip()
        if re.fullmatch(r"20\d\d", ln):
            ano = ln
            continue
        mm = re.match(r"^(I{1,3}|IV)\s+((?:-?\d+,\d+\s*)+)$", ln)
        if ano and mm:
            total.setdefault(f"{ano}T{ROMANOS[mm.group(1)]}", num(mm.group(2).split()[-1]))

    def junta(velho, novo):
        d = {k: v for k, v in velho}
        d.update(novo)
        return [[k, d[k]] for k in sorted(d)]

    return {
        "periodo": periodo,
        "publicacao": pub_url,
        "pdf": pdf_url,
        "total": junta(anterior.get("total", []), total),
        "nao_petrolifero": junta(anterior.get("nao_petrolifero", []), nao_pet),
        "petrolifero": junta(anterior.get("petrolifero", []), pet),
    }


# ---------------------------------------------------------------- main
def main():
    dados = json.loads(DATA.read_text()) if DATA.exists() else {}
    erros = []
    tarefas = {
        "cambio": lambda: cambio(),
        "inflacao": lambda: inflacao(),
        "taxa_bna": lambda: taxa_bna(dados.get("taxa_bna", {})),
        "brent": lambda: brent(),
        "pib": lambda: pib(dados.get("pib", {})),
    }
    for chave, f in tarefas.items():
        try:
            dados[chave] = f()
            print(f"ok   {chave}")
        except Exception as e:  # mantém o valor anterior
            erros.append(f"{chave}: {e}")
            print(f"ERRO {chave}: {e}", file=sys.stderr)
            traceback.print_exc()
    dados["actualizado"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dados["erros"] = erros
    DATA.parent.mkdir(parents=True, exist_ok=True)
    DATA.write_text(json.dumps(dados, ensure_ascii=False, separators=(",", ":")))
    # falha só se nenhuma fonte funcionou
    return 1 if len(erros) == len(tarefas) else 0


if __name__ == "__main__":
    sys.exit(main())
