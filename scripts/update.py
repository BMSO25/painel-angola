#!/usr/bin/env python3
"""Recolhe os indicadores macroeconómicos de Angola e grava data/data.json.

Fontes:
  - BNA  (www.bna.ao)  câmbio USD/AOA e EUR/AOA, taxa BNA, inflação homóloga (dados do INE)
  - INE  (www.ine.gov.ao)  PIB trimestral e PIB não petrolífero (publicação "Contas Nacionais Trimestrais")
  - INE  comércio externo mensal (top 5 produtos e países) e população (projecções)
  - EIA  (www.eia.gov)  preço semanal do Brent
  - BODIVA (www.bodiva.ao)  cotações diárias das acções cotadas em bolsa

Cada fonte é tratada à parte: se uma falhar, mantêm-se os valores anteriores dessa fonte.
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "data.json"
UA = {"User-Agent": "Mozilla/5.0 (painel-angola; actualizacao diaria)"}
BNA = "https://www.bna.ao/service/rest"
INE = "https://www.ine.gov.ao"
EIA_BRENT = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RBRTE&f=W"
BODIVA = "https://www.bodiva.ao/website/api"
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
    if anterior.get("publicacao") == pub_url and anterior.get("total") and not os.environ.get("FORCAR"):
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



# ---------------------------------------------------------------- INE (comércio externo)
# Nome do país (como o INE o escreve) -> código ISO, para traduzir no painel
PAISES = {
    "China": "CN", "Índia": "IN", "Indonésia": "ID", "Emirados Árabes Unidos": "AE", "Itália": "IT",
    "Myanmar": "MM", "França": "FR", "Tailândia": "TH", "Bélgica": "BE", "República Democrática do Congo": "CD",
    "Namíbia": "NA", "Singapura": "SG", "Coreia do Sul": "KR", "Estados Unidos da América": "US",
    "Países Baixos": "NL", "Portugal": "PT", "Libéria": "LR", "Brasil": "BR", "Alemanha": "DE",
    "África do Sul": "ZA", "Argentina": "AR", "Espanha": "ES", "Reino Unido": "GB", "Japão": "JP",
    "Taiwan": "TW", "Malásia": "MY", "Turquia": "TR", "Canadá": "CA", "Togo": "TG", "Bahamas": "BS",
    "Noruega": "NO", "Suíça": "CH", "Rússia": "RU", "Vietname": "VN", "Arábia Saudita": "SA", "Omã": "OM",
    "Israel": "IL", "Zâmbia": "ZM", "Congo": "CG", "Gabão": "GA", "Nigéria": "NG", "Austrália": "AU",
    "México": "MX", "Uruguai": "UY", "Chile": "CL", "Egipto": "EG", "Marrocos": "MA", "Paquistão": "PK",
    "Hong Kong": "HK", "Mauritânia": "MR", "Polónia": "PL", "Suécia": "SE", "Dinamarca": "DK",
    "Irlanda": "IE", "Grécia": "GR", "Croácia": "HR", "Bangladesh": "BD", "Sri Lanka": "LK", "Filipinas": "PH",
}

def _grupo_ok(gs):
    """Grupos de um número escrito com espaços: '2 232 075' -> o 1.º tem 1-3 dígitos, os outros 3."""
    return bool(gs) and re.fullmatch(r"\d{1,3}", gs[0]) and all(re.fullmatch(r"\d{3}", g) for g in gs[1:])


def _ler_linha(tokens):
    """tokens = valores (3 números com espaços) + taxa mensal + taxa homóloga + estrutura.
    Os números têm espaços nos milhares, por isso há várias leituras possíveis; escolhe a
    que é coerente com as taxas de variação publicadas."""
    estrutura = num(tokens[-1])
    resto = tokens[:-1]
    # posições dos tokens que terminam uma taxa (têm vírgula ou são NA)
    fins = [i for i, t in enumerate(resto) if "," in t or t.upper() == "NA"]
    if len(fins) < 2:
        raise ValueError(f"linha sem taxas: {tokens}")
    f1, f2 = fins[-2], fins[-1]
    if f2 != len(resto) - 1:
        raise ValueError(f"linha inesperada: {tokens}")

    def taxa(gs):
        if len(gs) == 1 and gs[0].upper() == "NA":
            return None
        txt = " ".join(gs)
        neg = txt.startswith("(")
        txt = txt.strip("()").replace(" ", "")
        return -num(txt) if neg else num(txt)

    def valores(gs, k=3):
        if k == 0:
            if not gs:
                yield []
            return
        if not gs:
            return
        if gs[0] == "nd":
            for r in valores(gs[1:], k - 1):
                yield [None] + r
            return
        for j in range(1, len(gs) + 1):
            if not _grupo_ok(gs[:j]):
                break
            for r in valores(gs[j:], k - 1):
                yield [int("".join(gs[:j]))] + r

    melhor = None
    for a in range(0, 4):  # grupos de milhares antes da vírgula da taxa homóloga
        ini2 = f2 - a
        if ini2 <= f1:
            break
        for b in range(0, 4):  # idem para a taxa mensal
            ini1 = f1 - b
            if ini1 < 1:
                break
            g1, g2 = resto[ini1:f1 + 1], resto[ini2:f2 + 1]
            if resto[f1 + 1:ini2]:
                continue
            try:
                mensal, homologa = taxa(g1), taxa(g2)
            except ValueError:
                continue
            for v in valores(resto[:ini1]):
                e = 0.0
                for x, y, t in ((v[1], v[2], mensal), (v[0], v[2], homologa)):
                    if t is not None and x and y is not None:
                        e += abs((y / x - 1) * 100 - t) / (abs(t) + 1)
                    elif t is not None:
                        e += 0.5
                if melhor is None or e < melhor[0]:
                    melhor = (e, v, mensal, homologa)
    if melhor is None:
        raise ValueError(f"não consegui ler a linha: {tokens}")
    _, v, mensal, homologa = melhor
    return {"anterior_ano": v[0], "anterior_mes": v[1], "valor": v[2],
            "var_mensal": mensal, "var_homologa": homologa, "peso": estrutura}


def _tabela_ece(bloco):
    out = []
    for ln in bloco.splitlines():
        ln = re.sub(r"^\s*\d+\s+(?=[A-Za-zÀ-ÿ])", "", ln.strip())  # tira o n.º do grupo de produtos
        toks = ln.split()
        if len(toks) < 6 or not re.fullmatch(r"\d+,\d+", toks[-1]):
            continue
        i = next((k for k, t in enumerate(toks) if re.fullmatch(r"\(?\d+|nd", t)), None)
        if not i:
            continue
        linha = _ler_linha(toks[i:])
        linha["nome"] = " ".join(toks[:i])
        out.append(linha)
    return out


def comercio(anterior: dict):
    home = html.unescape(get(INE + "/").text)
    m = re.search(r'href="(/publicacoes/detalhes/[^"]+)"[^>]*>(?:(?!</a>).)*?Estat[ií]stica do Com[eé]rcio Externo \(ECE\)\s*,?\s*([^<(]*)', home, re.S)
    if not m:
        raise ValueError("comércio externo: publicação não encontrada")
    pub_url = INE + m.group(1)
    periodo = html.unescape(re.sub(r"\s+", " ", m.group(2))).strip(" ,")
    if anterior.get("publicacao") == pub_url and anterior.get("exportacao") and not os.environ.get("FORCAR"):
        return anterior
    pub = get(pub_url).text
    pdf = re.search(r'href="(/Arquivos/arquivosCarregados/[^"]+\.pdf)"', pub, re.I)
    if not pdf:
        raise ValueError("comércio externo: PDF não encontrado")
    pdf_url = INE + pdf.group(1)
    texto = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(get(pdf_url).content)).pages)

    mm = re.search(r"Resultados Globais do Comércio Externo de Bens\s*\n(.*?)\n\s*Indicadores", texto, re.S)
    mes = re.search(r"Indicadores\s*\n(.*?)Taxa de Variação", texto, re.S)
    meses_txt = re.findall(r"(Janeiro|Fevereiro|Março|Abril|Maio|Junho|Julho|Agosto|Setembro|Outubro|Novembro|Dezembro)\s+(\d{4})", mes.group(1) if mes else "")
    MESES = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
    referencia = f"{meses_txt[-1][1]}-{MESES.index(meses_txt[-1][0]) + 1:02d}" if meses_txt else None

    def secao(cab, fim):
        b = texto.split(cab)[-1].split(fim)[0]
        exp_, imp_ = b.split("\nImportação", 1)
        return _tabela_ece(exp_.split("\nExportação", 1)[-1]), _tabela_ece(imp_)

    pe, pi = secao("Quadro 2  – Exportação e Importação de Bens por Principais Parceiros", "Fonte:")
    ge, gi = secao("Quadro 3  – Grupos de Produtos de Exportação e Importação", "Fonte:")

    def top(linhas, paises=False):
        total = next(l for l in linhas if l["nome"].startswith("Total"))
        itens = [l for l in linhas if not l["nome"].startswith(("Total", "Outros"))]
        itens.sort(key=lambda l: l["peso"], reverse=True)
        res = []
        for l in itens[:5]:
            d = {"nome": l["nome"], "peso": l["peso"], "valor": l["valor"], "var_homologa": l["var_homologa"]}
            if paises:
                d["iso"] = PAISES.get(l["nome"])
            res.append(d)
        return {"total": total["valor"], "var_homologa": total["var_homologa"], "produtos" if not paises else "paises": res}

    exp_p, imp_p = top(ge), top(gi)
    exp_c, imp_c = top(pe, True), top(pi, True)
    if len(exp_p["produtos"]) < 5 or len(imp_p["produtos"]) < 5 or len(exp_c["paises"]) < 5:
        raise ValueError("comércio externo: tabela incompleta")
    exp_p["paises"], imp_p["paises"] = exp_c["paises"], imp_c["paises"]
    return {"periodo": periodo, "referencia": referencia, "publicacao": pub_url, "pdf": pdf_url,
            "unidade": "milhões de Kz", "exportacao": exp_p, "importacao": imp_p}


# ---------------------------------------------------------------- INE (população)
def populacao():
    page = get(INE + "/inicio/preview?value=populacao").text
    m = re.search(r"(/Arquivos/SeriesTemporais/[^'\"]+\.xlsx)", page)
    if not m:
        raise ValueError("população: ficheiro não encontrado")
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(get(INE + m.group(1)).content), data_only=True)
    serie = {}
    for row in wb.active.iter_rows(values_only=True):
        if len(row) >= 2 and row[0] is not None and re.fullmatch(r"\d{4}", str(row[0]).strip()):
            try:
                serie[int(str(row[0]).strip())] = int(float(str(row[1]).replace(" ", "")))
            except (TypeError, ValueError):
                pass
    anos = sorted(serie)
    if len(anos) < 2:
        raise ValueError("população: poucos anos")
    cresc = []
    for a, b in zip(anos, anos[1:]):
        taxa = ((serie[b] / serie[a]) ** (1 / (b - a)) - 1) * 100  # média anual se houver intervalo
        cresc.append({"de": a, "ate": b, "taxa": round(taxa, 2)})
    return {"serie": [[a, serie[a]] for a in anos], "crescimento": cresc,
            "ficheiro": INE + m.group(1), "ano_actual": datetime.now().year}


# ---------------------------------------------------------------- BODIVA
# nome curto e nome completo das empresas cotadas; uma acção nova aparece com o código da bolsa
EMPRESAS = {
    "BAIAAAAA": ("BAI", "Banco Angolano de Investimento"),
    "BCGAAAAA": ("Caixa Angola", "Banco Caixa Geral Angola"),
    "BDVAAAAA": ("BODIVA", "Bolsa de Dívida e Valores de Angola"),
    "BFAAAAAA": ("BFA", "Banco de Fomento Angola"),
    "ENSAAAAA": ("ENSA", "ENSA Seguros de Angola"),
    "SBAOAAAA": ("Standard Bank", "Standard Bank de Angola"),
    "UNTLAAAA": ("Unitel", "Unitel"),
}


def _bodiva_accao(cod, limite):
    negocios = get(f"{BODIVA}/GetAllDaillyTradeAmountVariation_no.php",
                   params={"securityCode": cod, "timeline": 0}).json()
    negocios.sort(key=lambda n: str(n["Data"]))
    fecho, montante = {}, {}
    for n in negocios:
        d = str(n["Data"])[:10]
        fecho[d] = float(n["Preco"])  # o último negócio do dia é o preço de fecho
        montante[d] = montante.get(d, 0.0) + float(n.get("Montante") or 0)
    dias_neg = sorted(fecho)
    if not dias_neg:
        return None
    ult = dias_neg[-1]
    ant = dias_neg[-2] if len(dias_neg) > 1 else None
    curto, nome = EMPRESAS.get(cod, (cod.rstrip("A") or cod, cod))
    return {
        "codigo": cod, "curto": curto, "nome": nome,
        "preco": fecho[ult], "data": ult,
        "var_dia": round((fecho[ult] / fecho[ant] - 1) * 100, 2) if ant else None,
        "montante_dia": round(montante[ult]),
        "cotada_desde": dias_neg[0],
        "historico": [[d, fecho[d]] for d in dias_neg if d >= limite],
    }


def bodiva(anterior: dict, dias=1100):
    """Acções cotadas: preço de fecho e histórico diário de ~3 anos.
    Se uma acção falhar, mantém-se o que havia dela."""
    from concurrent.futures import ThreadPoolExecutor
    valores = get(f"{BODIVA}/GetAllSecuritiesTrades_no.php").json()
    # as acções são os valores mobiliários activos sem data de maturidade
    codigos = sorted(v["VM"] for v in valores if v.get("Estado") == "Activo" and not v.get("Maturidade"))
    if not codigos:
        raise ValueError("BODIVA: lista de acções vazia")
    resumo = get(f"{BODIVA}/GetAllMarketSummary_no.php").json()
    sessao = max((r["TRANS_DATE"] for r in resumo if r.get("TRANS_DATE")), default=None)
    limite = (date.today() - timedelta(days=dias)).isoformat()
    antes = {a["codigo"]: a for a in (anterior or {}).get("accoes", [])}

    def uma(cod):
        try:
            return _bodiva_accao(cod, limite)
        except Exception as e:  # noqa: BLE001
            print(f"aviso BODIVA {cod}: {e}", file=sys.stderr)
            return antes.get(cod)

    with ThreadPoolExecutor(max_workers=4) as ex:
        accoes = [a for a in ex.map(uma, codigos) if a]
    if not accoes:
        raise ValueError("BODIVA: sem negócios")
    na_sessao = [r for r in resumo if r.get("TRANS_DATE") == sessao]
    return {
        "sessao": sessao,
        "montante_accoes": round(sum(float(r["TURNOVER_VALUE"]) for r in na_sessao if r.get("TYPOLOGY_AUX") == "2")),
        "montante_total": round(sum(float(r["TURNOVER_VALUE"]) for r in na_sessao)),
        "accoes": accoes,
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
        "comercio": lambda: comercio(dados.get("comercio", {})),
        "populacao": lambda: populacao(),
        "bodiva": lambda: bodiva(dados.get("bodiva", {})),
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
