# Painel de indicadores macroeconómicos de Angola

Painel bilingue (português / inglês) para o site www.bmsoconsulting.com, com dez indicadores:

| Indicador | Fonte | Como se actualiza |
|---|---|---|
| Crescimento real do PIB (var. homóloga trimestral) | INE, Contas Nacionais Trimestrais | Robô diário lê a publicação mais recente (PDF) |
| Crescimento real do PIB não petrolífero | INE, idem | idem |
| Inflação nacional (IPCN, var. homóloga) | INE, publicada pelo BNA | Em tempo real, quando a página abre, e também pelo robô |
| Taxa de câmbio USD/AOA e EUR/AOA | BNA, taxa de referência | Em tempo real e pelo robô |
| Taxa BNA | BNA | Em tempo real e pelo robô; cada mudança fica no histórico |
| Brent (média semanal) | EIA | Robô diário |
| Top 5 das exportações e importações (por produtos e por países) | INE, Estatística do Comércio Externo (mensal) | Robô diário lê a publicação mais recente (PDF) |
| Taxa de crescimento da população | INE, séries temporais (projecções) | Robô diário |
| Cotações das acções cotadas (BAI, BFA, BODIVA, Caixa Angola, ENSA, Standard Bank, Unitel) | BODIVA | Em tempo real, quando a página abre (no endereço público), e pelo robô, que guarda o histórico diário |

## Como funciona

- `index.html` é o painel. Não usa bibliotecas externas; os gráficos são SVG.
- `data/data.json` guarda as séries. É regenerado por `scripts/update.py`.
- `.github/workflows/actualizar-dados.yml` corre o `update.py` todos os dias às 07:00 e às 17:00 (hora de Luanda) no GitHub e grava o `data.json` novo.
- Se uma fonte falhar num dia, os valores anteriores dessa fonte mantêm-se, e o erro fica registado em `data.json` → `erros`.

Parâmetros do endereço: `?lang=en` (abre em inglês), `?tema=escuro` (fundo escuro) e `?embed=1` (fundo transparente). O visitante também pode trocar de língua no botão PT/EN.

## Testar localmente

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/update.py
python3 -m http.server 8090   # abrir http://localhost:8090
```

## Colocar no site (GoDaddy Websites + Marketing)

1. Editar o site → **Adicionar secção** → procurar **HTML**.
2. Colar o conteúdo de `embed-godaddy.html`. O painel ajusta a altura sozinho. Para abrir em inglês, acrescentar `&lang=en` ao endereço.
3. **Publicar**.
