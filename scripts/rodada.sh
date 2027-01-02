#!/usr/bin/env bash
# Uma rodada do coletor. De dia: coleta, grava e, se faltar sorteio, tenta mais 2 vezes.
# A partir das 18 h do México: fica de plantão até sair o sorteio das 21 h (limite 23:40),
# porque o GitHub costuma atrasar horas as execuções agendadas da madrugada.
set -u
hora() { TZ=UTC6 date +%-H%M; }          # hora do México como número: 2125
COLETOR="${COLETOR:-python scripts/atualiza_melate.py}"
PAUSA="${PAUSA:-600}"

gravar() {
  git add data/
  if git diff --cached --quiet; then echo "Sem mudanças nos dados."; return 0; fi
  git commit -q -m "Atualiza resultados $(date -u +'%Y-%m-%d %H:%M')"
  git pull -q --rebase origin "$RAMO" && git push -q origin "HEAD:$RAMO" && return 0
  git rebase --abort 2>/dev/null; echo "⚠ Não consegui enviar agora; tento na próxima volta."; return 1
}

RAMO="${RAMO:-$(git rev-parse --abbrev-ref HEAD)}"
inicio=$(hora)
$COLETOR; estado=$?
gravar || exit 1
# 0 = em dia, 3 = falta sorteio; qualquer outro código é erro de verdade.
if [ "$estado" -ne 0 ] && [ "$estado" -ne 3 ]; then exit "$estado"; fi

if [ "$inicio" -ge 1800 ]; then
  while [ "$(hora)" -ge 1800 ] && [ "$(hora)" -lt 2120 ]; do
    # Espera o sorteio das 19 h (19:20) e depois o das 21 h (21:20).
    if [ "$(hora)" -lt 1920 ]; then alvo="19:20"; else alvo="21:20"; fi
    falta=$(( $(TZ=UTC6 date -d "$alvo" +%s) - $(date +%s) ))
    echo "⏸ De plantão até $alvo (México)"; sleep $(( falta > 0 ? falta : 1 ))
    $COLETOR --solo-paginas; estado=$?
    gravar || true
  done
  while [ "$estado" -ne 0 ] && [ "$(hora)" -ge 2120 ] && [ "$(hora)" -lt 2340 ]; do
    sleep "$PAUSA"
    $COLETOR --solo-paginas; estado=$?
    gravar || true
  done
else
  for _ in 1 2; do
    [ "$estado" -eq 3 ] || break
    sleep "$PAUSA"
    $COLETOR --solo-paginas; estado=$?
    gravar || true
  done
fi
# Faltar sorteio não é falha: a próxima rodada completa.
[ "$estado" -eq 3 ] && estado=0
exit "$estado"
