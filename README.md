# lol-live

Bot de Discord que vigia jogadores e avisa quando eles entram em partida,
com o link de espectador do cliente do LoL.

## Como funciona

- `/registrar SeuNick#TAG` guarda o `puuid` do jogador no servidor.
- A cada 45 s o bot consulta `spectator-v5` para cada jogador cadastrado.
- Quando a partida começa, posta um embed no canal configurado com campeão,
  posição, fila, tempo de jogo, o time e o link `lolspectator://`.
- O estado é por `gameId`: o aviso sai uma vez por partida.

## 1. Criar o bot

1. <https://discord.com/developers/applications> → **New Application**.
2. Aba **Bot** → **Reset Token** → copie o token.
3. Aba **OAuth2 → URL Generator**: escopos `bot` + `applications.commands`;
   permissões `Send Messages` e `Embed Links`. Use a URL gerada para convidar.
4. Guarde o token:

```bash
mkdir -p ~/.config/lol-live && chmod 700 ~/.config/lol-live
printf '%s' 'SEU_TOKEN' > ~/.config/lol-live/key
chmod 600 ~/.config/lol-live/key
```

A chave da Riot é lida de `~/.config/lol-analise/key` (a mesma do dashboard),
ou de `RIOT_API_KEY`.

## 2. Rodar

```bash
cd ~/Projects/lol-live
.venv/bin/python bot.py
```

Comandos no Discord:

| comando | o que faz |
|---|---|
| `/canal #avisos` | define o canal (precisa de Gerenciar Servidor) |
| `/registrar Nick#TAG [plataforma]` | adiciona jogador (padrão `br1`) |
| `/remover Nick#TAG` | remove |
| `/filas` | quais filas geram aviso — `todas` (padrão) ou ids: `420,440` |
| `/lista` | mostra quem está vigiado e quem está em partida |
| `/lol historico [jogador]` | histórico simplificado + análise completa por menu |
| `/verificar` | força uma checagem agora |

## 3. Deixar rodando

```bash
systemctl --user edit --force --full lol-live.service
```

```ini
[Unit]
Description=LoL live tracker
After=network-online.target

[Service]
WorkingDirectory=/home/reinoldo/Projects/lol-live
ExecStart=/home/reinoldo/Projects/lol-live/.venv/bin/python bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now lol-live
journalctl --user -u lol-live -f
```

## Limitações

- O link `lolspectator://spectator/{PLATAFORMA}/{gameId}/{encryptionKey}` abre o
  **cliente** do LoL; no Linux (sem cliente) ele não tem para onde ir. Teste o
  formato no seu cliente — se o seu não abrir, me avise que ajusto.
- O jogador precisa ter **espectador habilitado** (padrão em ranqueada).
- Partida custom/treino e alguns modos não aparecem no spectator.
- O `spectator-v5` não informa a posição dos jogadores: o bot infere pela posição
  mais comum nas últimas 3 ranqueadas de cada um (cache de 6 h) e usa Smite como
  fallback para jungla.
- O estado fica em memória: reiniciar o bot no meio de uma partida gera um
  aviso repetido.
- A chave da Riot aqui é uma **Personal API Key** (não expira). Se um dia voltar
  a usar a Development key, ela morre em 24 h e o bot passa a logar
  `chave da Riot inválida ou expirada` até você trocar o arquivo.
- `spectator-v5` custa 1 request por jogador a cada 45 s. Com 20 jogadores são
  ~27 req/min, dentro do limite de 100/2min.

## Histórico do LoL

`/lol historico [jogador]` busca as 10 partidas mais recentes no `match-v5` e
mostra resultado, campeão, K/D/A, CS, duração e fila. O menu seleciona uma
partida e a análise completa busca `match-v5` + `timeline`: KDA, CS/min, ouro,
dano, visão, itens, objetivos, participação, mortes antes dos 14 min e a
diferença de ouro/CS/XP contra o lane opponent aos 14 min.

- As respostas ficam em cache em `data/lol_matches/` (partida é imutável), então
  reabrir o mesmo histórico não gasta requests.
- Consome a mesma cota da chave pessoal (100 req/2min): 10 partidas na primeira
  consulta + 1 timeline por partida selecionada; depois é cache.

## Deadlock

O Watcher também vigia Deadlock, em um canal separado (`#partidas-deadlock`).

| comando | o que faz |
|---|---|
| `/deadlock canal` | cria/define o canal (padrão `#partidas-deadlock`) |
| `/deadlock registrar <SteamID64, ID 32 bits, URL ou nome>` | adiciona jogador |
| `/deadlock remover <nome ou ID>` | remove |
| `/deadlock lista` | jogadores vigiados e quem está em partida |
| `/deadlock historico [jogador]` | últimas partidas + análise completa por menu |
| `/deadlock filas` | `todas` (padrão), `rankeada`, `normal` ou `street` |
| `/deadlock painel` | reposta o painel |
| `/deadlock verificar` | força a checagem |

Limitações do Deadlock:

- A API só expõe as ~200 partidas ao vivo do "Watch" do jogo. Quem está fora
  desse topo não é detectado ao vivo; o resultado aparece no painel
  ("Últimas 24 h") quando a partida termina.
- O card mostra os times (Amber/Sapphire) com herói, nick e rank; Street Brawl
  aparece como 4v4. Durante a partida também mostra net worth dos times +
  vantagem, espectadores/vagas e, no Street Brawl, o placar de rounds (atualiza
  a cada 2 min).
- `/deadlock historico` usa `/v1/players/{id}/match-history`; ao escolher uma
  partida, a análise busca `/v1/matches/{id}/metadata` (KDA, almas/min, farm,
  dano, mortes antes dos 14 min, estruturas e Mid Boss).
- O rank vem do último match ranqueado (`/v1/players/rank`); quem não jogou
  ranqueada recentemente aparece como "Sem elo".
