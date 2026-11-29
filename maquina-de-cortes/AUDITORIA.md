# Auditoria do projeto — desempenho e funcionalidades

Data: 2026-11-28 · Branch: `feat/youtube-publish`

Saúde do projeto no momento da auditoria: **146 pytest e 31 vitest passando, `tsc` limpo, `oxlint` com 2 avisos.**

Legenda: ✅ feito · 🚧 em andamento · ⬜ pendente

---

## Linha do tempo real (projeto 14: vídeo de 21 min, 1080p60, template gameplay)

Tirada de `data/logs/worker.log`, antes das melhorias.

| Etapa | Duração | Observação |
|---|---|---|
| Preparar o vídeo (áudio, proxy e miniaturas) | **3m36s** | bloqueia tudo o que vem depois |
| Transcrição | 3m15s | em paralelo com o reenquadramento |
| Reenquadramento (cenas e rostos) | **4m43s** | ficou pronto só 10 s antes da análise acabar |
| Análise (Ollama) | 1m38s | |
| 10 renders | 3m29s | um por vez, ~20 s cada |
| **Total depois do download** | **~12 min** | |

---

## Desempenho

### ✅ 1. Começar a transcrição assim que o áudio estiver pronto
Hoje a transcrição espera o proxy inteiro (`worker/tasks.py`, `handle_probe_proxy`), mas só precisa do
`audio.wav`. Separar em dois jobs: um extrai o áudio e já enfileira a transcrição; o proxy e as miniaturas
rodam em paralelo (proxy em NVENC e Whisper em CUDA cabem juntos em 8 GB). Ganho estimado: ~3 min (~25%).

### ✅ 2. Proxy mais rápido
`services/proxy.py`: decodificação e redimensionamento hoje são feitos no processador. Usar `-hwaccel cuda` +
`scale_cuda`, e limitar o proxy a **30 fps** (o de 60 fps dobra o trabalho do encoder e do reenquadramento,
que decodifica o proxy inteiro só para pegar 5 quadros por segundo).

### ✅ 3. Reenquadramento em uma única leitura
PySceneDetect e `detect_faces` decodificam o proxy cada um por conta própria (`services/reframer.py`). Com o
item 1, essa etapa vira o caminho crítico. Juntar numa só leitura (com proxy a 30 fps) deve cortar 40–60%.

### ✅ 4. Dois renders ao mesmo tempo e slot próprio para render
`HEAVY_SLOTS = 1` (`worker/runner.py`): render, transcrição, análise e pacote para postar dividem um slot só.
Proposta: slot "ML" (Whisper e Ollama, um por vez) + slot "encode" com 2 renders simultâneos.
Ganho estimado: ~40% na etapa de render.

### ⬜ 5. IA paga lendo os trechos em paralelo
`services/highlighter.py`: os trechos de 8 min vão um depois do outro, mas são independentes. Com
Claude/OpenRouter, 3–4 chamadas simultâneas. No Ollama continua sequencial (VRAM).

### ⬜ 6. SSE fazendo consultas sem necessidade
`events.py`: 4 consultas a cada 0,5 s + 2–3 por job atualizado (`job_target`, N+1). Checar
`PRAGMA data_version` antes de consultar e guardar em cache o nome do alvo de cada job.

### ✅ 4b. Render decodificando na GPU (achado no benchmark do item 4)
Com 2 renders simultâneos o ganho foi só ~13%: cada render passou de ~21 s para ~36 s. O modo gameplay é
todo filtro do ffmpeg, e a fonte AV1 é decodificada na CPU — os dois renders disputam os mesmos núcleos.
Usar `-hwaccel cuda` na entrada do render (como no proxy) deve destravar o paralelismo. O piped
(`reframer.render_piped`) também decodifica na CPU.

### ⬜ 7. Menores
- Cada render relê e reprocessa o `transcript.json` inteiro (`tasks.py`, `_render`).
- Bundle principal do frontend com 545 KB; só o Editor é lazy. Downloads, Settings e Queue também poderiam ser.

---

## Robustez e segurança

- ⬜ **Chaves de API legíveis por outros usuários**: `config.py` (`save_user_settings`) grava `settings.json`
  com 0644. O `social_store.py` já usa 0600 — usar o mesmo padrão.
- ⬜ **API local sem proteção contra outros sites**: sem `TrustedHostMiddleware` (DNS rebinding) nem checagem
  de `Origin`; `/projects/upload` aceita corpo cru.
- ⬜ **`ollama.log` sem rotação** (já com 1,4 MB); os logs da API e do worker têm.
- ⬜ **Disco**: `data/downloads` com 16 GB e a limpeza não mexe nas fontes. Ação "Arquivar projeto" (apaga
  fonte + proxy, mantém cortes exportados, transcrição e textos).
- ⬜ **2 avisos do lint** em `PostPackPanel.tsx` (`setState` dentro de `useEffect`).

---

## Funcionalidades

Do roadmap (`ai-studio/ideias-de-novas-features.md`), na ordem sugerida:
1. ⬜ **#4 Notas comprimidas** — segunda passada ranqueando os ~25 melhores candidatos numa chamada só.
2. ⬜ **#6 Remover silêncios e "éé/hum"** — tempos por palavra já existem.
3. ⬜ **#11 Pasta monitorada** e **#12 busca nas transcrições (FTS5)**.

Ideias novas:
- ⬜ **Agendar publicação** (YouTube `publishAt`): "1 corte por dia às 18h".
- ⬜ **Trazer as métricas de volta** (views dos vídeos publicados ao lado da nota da IA; alimenta #5/#23).
- ⬜ **Aviso quando o projeto termina** (notificação do sistema ou som).
- ⬜ **Playlist inteira → projetos em lote**.

---

## Registro do que foi feito

_(atualizado conforme as melhorias entram)_

### 2026-11-28 — itens 1, 2 e 4 (pipeline em paralelo)

**Item 1: a transcrição começa logo depois do áudio**
- `handle_probe_proxy` (`worker/tasks.py`) agora só faz probe, áudio e forma de onda (~2 s num vídeo de 21 min)
  e já enfileira a transcrição.
- Novo job **`proxy`** (slot leve) gera o proxy e as miniaturas em paralelo com a transcrição e, ao terminar,
  enfileira o `reframe` (que precisa do proxy).
- Novo campo `Project.media_pending` (migração automática): `true` enquanto o proxy está sendo gerado. O player
  do projeto e o editor esperam por ele; o frontend recarrega os arquivos quando ele volta a `false`.
- "Preparar de novo" (`prepare_only`) continua funcionando: o job `proxy` é quem deixa o projeto pronto.
- A estimativa de tempo (`estimate.py`) agora conta só o áudio na etapa "Preparar vídeo".

**Item 2: proxy na GPU e a 30 fps** (`services/proxy.py`)
- Decodificação NVDEC + `scale_cuda` quando o encoder é NVENC; fontes acima de 30 fps viram proxy de 30 fps
  (o reenquadramento também decodifica metade dos quadros).
- Fallback automático: GPU inteira → só NVENC (decodificação na CPU) → libx264.
- Benchmark (2 min da fonte AV1 1080p60 do projeto 14): **14,7 s / 980% de CPU → 9,4 s / 83% de CPU**.
  Proxy do vídeo inteiro (21 min): **51 s**.

**Item 4: slots do worker e renders simultâneos** (`models.py`, `queue.py`, `worker/runner.py`)
- Três slots: `ml` (transcrição, análise, pacote para postar; 1 por vez), `encode` (render; **2 por vez**) e
  `light` (download, probe, proxy, reframe, revisão, publicação; 2 por vez). Render de um projeto não trava
  mais a transcrição de outro.
- `claim` pula render/capa de projetos que ainda têm `probe_proxy`/`proxy`/`reframe` pendente (eles precisam
  do proxy e dos rostos).
- Seguro para paralelismo: lock por projeto na análise de rostos (dois renders não refazem o `faces.json`
  juntos), lock ao escolher o nome do MP4 final, e o avanço da etapa "render" do projeto passou a rodar
  depois do status final do job (`AFTER_FINISH`), senão dois renders terminando juntos deixavam o projeto
  preso em "renderizando".

**Testes:** 146 pytest existentes ajustados ao fluxo novo + `tests/test_parallel_pipeline.py` (slots, args do
proxy, render esperando a preparação, renders paralelos fechando a etapa). Vitest, `tsc` e build ok.

**Validação real** (mesmo vídeo e opções do projeto 14, instância isolada na porta 8001, sem tocar em `data/`):

| Etapa | Antes | Depois |
|---|---|---|
| Preparar (até a transcrição começar) | 3m36s | **2 s** |
| Proxy + miniaturas | dentro do "preparar" | 1m15s, em paralelo |
| Transcrição | 3m15s | 3m01s |
| Reenquadramento | 4m43s | 3m29s (proxy a 30 fps) |
| Análise (Ollama) | 1m38s | 1m49s |
| 10 renders | 3m29s (1 por vez) | 3m03s (2 por vez) |
| **Total** | **~12 min** | **7m56s (−34%)** |

Observações: os renders paralelos renderam pouco (ver item 4b). O reenquadramento terminou só 6 s antes da
análise: agora ele está quase no caminho crítico, o que reforça o item 3.

### 2026-11-29 — item 3 (reenquadramento numa leitura só)

**O que a medição mostrou** (trecho de 3 min do projeto 14, proxy 30 fps): cenas eram só ~13% do tempo (3,8 s);
rostos, 25,9 s — 55% no YuNet e 35% no MediaPipe. Juntar as leituras sozinho daria pouco. Testes de paralelismo
mostraram que a detecção é limitada pela banda de memória: threads ou processos extras não aumentam a vazão.

**O que mudou** (`services/reframer.py`, detalhes em `DECISIONS.md`):
- `analyze_video`: uma decodificação do proxy com `split` do ffmpeg → cenas (taxa cheia, já em ~256 px) e rostos
  (5 fps, 960×540) ao mesmo tempo; `analyze_project` só roda a parte que falta.
- YuNet no onnxruntime (modelo com entrada livre versionado em `assets/models/`), resultado idêntico ao OpenCV e
  ~2× mais rápido; 2 threads sem *spin*.
- Leitura dos lábios (MediaPipe) numa thread em paralelo com a detecção.
- Decodificação na GPU (NVDEC) com volta para a CPU se falhar; fps exato do ffprobe.

**Testes:** 6 novos em `test_reframer.py` (uma leitura = cada análise sozinha, fps 30000/1001, cancelamento, só o
que falta, volta para a CPU, YuNet onnxruntime = OpenCV). 156 pytest passando.

**Validação real** (vídeo inteiro do projeto 14, 21 min, proxy a 30 fps como o pipeline gera agora):

| | Antes | Depois |
|---|---|---|
| Tempo | 191 s (cenas 24 s + rostos 168 s) | **117 s (−39%)** |
| CPU | 1244 s | **561 s (−55%)** |
| Trocas de cena | 226 | 226 (6 deslocadas 1–2 quadros) |
| Rostos | 9163 | 9144 |

Ficou um pouco abaixo dos 40–60% estimados: depois das mudanças, o limite é a própria detecção (memória). Com a
metade da CPU livre, a transcrição e os renders que rodam ao mesmo tempo também ganham.

### 2026-11-29 — item 4b (render decodificando na GPU)

**O que a medição mostrou** (corte de 61 s do projeto 14, gameplay, fonte AV1 1080p60): com NVDEC a CPU do render
caiu pela metade, mas o tempo quase não mudou. A vazão somada dos 2 renders ficava presa em ~220–250 quadros/s: o
NVENC no preset `p5` codifica ~223 quadros/s em 1080×1920 (a RTX 3050 tem um encoder só). O NVDEC decodifica AV1 a
~1300 quadros/s, então não era ele.

**O que mudou** (`services/renderer.py`, `services/reframer.py`, `worker/tasks.py`; detalhes em `DECISIONS.md`):
- `-hwaccel cuda` na entrada do render por filtros e do render com crop variável, com tentativas GPU inteira → só
  NVENC → libx264. Fora da chave de cache (os MP4s já renderizados continuam valendo).
- Preset do NVENC `p5` → `p4`: VMAF 82,89 → 82,87 (normal) e 84,10 → 84,09 (high), mesmo tamanho de arquivo.
- Testado e descartado: crop + escala na GPU (o `crop` do ffmpeg 8.1 em quadros CUDA sai errado).

**Testes:** comando com `-hwaccel` e ordem das tentativas; job de render caindo de GPU → NVENC → x264. 158 pytest.

**Medições** (mesmo corte):

| Render | Antes | Depois |
|---|---|---|
| Gameplay, 1 corte | 18,7 s · 120 s de CPU | **15,0 s · 52 s de CPU** |
| Gameplay, 2 ao mesmo tempo | 36,4 s · 309 s de CPU | **29,4 s · 171 s de CPU** |
| Seguindo o rosto (piped, 42 s) | 25,5 s · 135 s de CPU | **18,9 s · 93 s de CPU** |

O que limita agora são os filtros na CPU (escala lanczos e legenda ASS), presos na banda de memória: dois grafos
em paralelo levam o dobro do tempo de um.

### Validação de ponta a ponta dos itens 3 e 4b

Mesmo vídeo e opções do projeto 14, instância isolada na porta 8001 (sem tocar em `data/`):

| Etapa | 28/11 (itens 1, 2 e 4) | 29/11 (+ itens 3 e 4b) |
|---|---|---|
| Preparar (até a transcrição começar) | 2 s | 2 s |
| Proxy + miniaturas | 1m15s | 1m07s |
| Transcrição | 3m01s | 3m02s |
| Reenquadramento | 3m29s | **2m07s** (termina 1m44s antes da análise) |
| Análise (Ollama) | 1m49s | 1m56s |
| 10 renders | 3m03s | **2m24s** |
| **Total** | **7m56s** | **7m26s** |

Desde a primeira medição (~12 min), o total caiu 38%. O reenquadramento saiu do caminho crítico, que agora é
transcrição → análise → renders. Daqui para frente, o que mais rende é a análise (item 5, só com IA paga) e os
renders (filtros na CPU).

