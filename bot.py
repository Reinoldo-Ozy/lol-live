#!/usr/bin/env python3
import asyncio
import io
import json
import logging
import os
import time
from collections import deque
from pathlib import Path

import datetime
import itertools

import discord
import requests

import deadlock
import lol_history
import render
import styles
from discord import app_commands
from discord.ext import tasks

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
REGISTRY = DATA / "registry.json"
KEYFILE = Path.home() / ".config" / "lol-live" / "key"
RIOT_KEYFILE = Path.home() / ".config" / "lol-analise" / "key"

PLATFORMS = {
    "br1": "americas", "na1": "americas", "la1": "americas", "la2": "americas",
    "euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe",
    "kr": "asia", "jp1": "asia", "oc1": "sea", "ph2": "sea", "sg2": "sea",
}
QUEUES = {
    0: "Custom", 400: "Normal Draft", 420: "Solo/Duo", 430: "Normal Blind",
    440: "Flex", 450: "ARAM", 480: "Swiftplay", 490: "Quickplay",
    700: "Clash", 720: "ARAM Clash", 900: "ARURF", 1020: "One for All",
    1200: "Nexus Blitz", 1300: "Nexus Blitz", 1400: "Ultimate Spellbook",
    1700: "Arena", 1710: "Arena", 1900: "URF", 2300: "Brawl",
    2400: "ARAM Mayhem",
    830: "Co-op vs IA", 840: "Co-op vs IA", 850: "Co-op vs IA",
    870: "Co-op vs IA", 880: "Co-op vs IA", 890: "Co-op vs IA",
}
GAME_MODES = {
    "CLASSIC": "Normal", "ARAM": "ARAM", "CHERRY": "Arena", "URF": "URF",
    "ARURF": "ARURF", "SWIFTPLAY": "Swiftplay", "BRAWL": "Brawl",
    "ONEFORALL": "One for All", "TUTORIAL": "Tutorial",
}


def queue_label(queue_id, game_mode=None):
    if queue_id in QUEUES:
        return QUEUES[queue_id]
    gm = str(game_mode or "").upper()
    return GAME_MODES.get(gm, game_mode or "?")


def match_summary(m, puuid, mid):
    info = (m or {}).get("info") or {}
    me = next((x for x in info.get("participants", [])
               if x.get("puuid") == puuid), None)
    if not me:
        return None
    qid = info.get("queueId")
    dur = int(info.get("gameDuration") or 0)
    cs = (int(me.get("totalMinionsKilled") or 0)
          + int(me.get("neutralMinionsKilled") or 0))
    csmin = round(cs / max(1.0, dur / 60), 1) if dur else 0.0
    ended = (info.get("gameEndTimestamp") or 0) / 1000
    if not ended:
        ended = (info.get("gameCreation") or 0) / 1000 + dur
    champ = me.get("championName") or "?"
    if me.get("championId"):
        cn = champion_name(me.get("championId"))
        if cn and not str(cn).startswith("campeão "):
            champ = cn
    return {
        "match": mid, "champ": champ,
        "win": bool(me.get("win")), "k": me.get("kills"),
        "d": me.get("deaths"), "a": me.get("assists"),
        "queue": qid, "mode": queue_label(qid, info.get("gameMode")),
        "csmin": csmin, "duration": dur, "ended": ended or time.time()}


ROLES = {"TOP": "topo", "JUNGLE": "jungla", "MIDDLE": "meio",
         "BOTTOM": "atirador", "UTILITY": "suporte"}
ACCENT = 0xD8F24A
CHANNEL_NAME = "partidas"
STICKY_DELAY = 6
STICKY_MIN_INTERVAL = 20


def env(name, fallback_file=None):
    v = os.environ.get(name, "").strip()
    if v:
        return v
    if fallback_file and Path(fallback_file).exists():
        return Path(fallback_file).read_text().strip()
    return ""


RIOT_KEY = env("RIOT_API_KEY", RIOT_KEYFILE)
TOKEN = env("DISCORD_TOKEN", KEYFILE)


def load():
    return json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {}


def save(reg):
    DATA.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(reg, indent=2, ensure_ascii=False))


_champs = {}


def champion_name(cid):
    global _champs
    if not _champs:
        try:
            ver = requests.get("https://ddragon.leagueoflegends.com/api/versions.json",
                               timeout=15).json()[0]
            data = requests.get(
                f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/pt_BR/champion.json",
                timeout=25).json()["data"]
            _champs = {int(v["key"]): v["name"] for v in data.values()}
        except Exception:
            _champs = {}
    return _champs.get(cid, f"campeão {cid}")


_hits = deque()


def throttle():
    while True:
        now = time.monotonic()
        while _hits and now - _hits[0] > 120:
            _hits.popleft()
        if len(_hits) < 95:
            _hits.append(now)
            return
        time.sleep(max(0.2, 120 - (now - _hits[0]) + 0.2))


def riot_get(url):
    throttle()
    for attempt in range(3):
        r = requests.get(url, headers={"X-Riot-Token": RIOT_KEY}, timeout=15)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 404:
            return None
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 3)) + 1)
            continue
        if r.status_code in (401, 403):
            raise RuntimeError("chave da Riot inválida ou expirada")
        time.sleep(1 + attempt)
    return None


def account_name(puuid, platform="br1"):
    regional = PLATFORMS.get(platform, "americas")
    acc = riot_get(f"https://{regional}.api.riotgames.com/riot/account/v1/"
                   f"accounts/by-puuid/{puuid}")
    return f"{acc['gameName']}#{acc['tagLine']}" if acc else "?"


def account_by_id(name, tag, platform="br1"):
    regional = PLATFORMS.get(platform, "americas")
    return riot_get(f"https://{regional}.api.riotgames.com/riot/account/v1/accounts/"
                    f"by-riot-id/{requests.utils.quote(name, safe='')}/"
                    f"{requests.utils.quote(tag, safe='')}")


def live_game(puuid, platform="br1"):
    return riot_get(f"https://{platform}.api.riotgames.com/lol/spectator/v5/"
                    f"active-games/by-summoner/{puuid}")


def spectate_link(game, platform):
    key = (game.get("observers") or {}).get("encryptionKey")
    if not key:
        return None
    return f"lolspectator://spectator/{platform.upper()}/{game['gameId']}/{key}"


class Client(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.reg = load()
        self.games = {}
        self.names = {}
        self.ranks = {}
        self.roles = {}
        self.history = self.load_history()
        self.panels = {}
        self.notices = {}
        self.teams = {}
        self.images = {}
        self.sticky_tasks = {}
        self.last_repost = {}
        self.dl = deadlock.Tracker()
        self.lh = lol_history.LolHistory(
            riot_get=riot_get, champion_name=champion_name,
            platforms=PLATFORMS, queues=QUEUES, game_modes=GAME_MODES,
            data_dir=DATA,
            reg=self.reg, accent=ACCENT)

    async def setup_hook(self):
        deadlock.add_commands(self, self.dl)
        self.lh.add_commands(self)
        await self.tree.sync()

    async def on_guild_join(self, guild):
        try:
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        except Exception as e:
            print("erro no sync:", e)
        channel = await self.ensure_channel(guild)
        if channel:
            await self.update_panel(guild.id, force=True)
        dl_channel = await self.dl.ensure_channel(self, guild)
        if dl_channel:
            await self.dl.update_panel(self, str(guild.id), force=True)
        print(f"entrou em {guild.name} · canal {channel}")

    async def refresh_players(self):
        mudou = False
        for gid, cfg in self.reg.items():
            players = cfg.get("players", {})
            for pu, p in list(players.items()):
                try:
                    name, tag = p["riot"].rsplit("#", 1)
                    acc = await asyncio.to_thread(account_by_id, name, tag,
                                                  p.get("platform", "br1"))
                except Exception as e:
                    print("refresh:", e)
                    continue
                if not acc or acc["puuid"] == pu:
                    continue
                novo = acc["puuid"]
                players.pop(pu, None)
                p = dict(p)
                p["puuid"] = novo
                players[novo] = p
                self.ranks.pop(pu, None)
                self.games.pop(pu, None)
                mudou = True
                print(f"puuid atualizado: {p['riot']}")
        if mudou:
            save(self.reg)

    def last_match_of(self, puuid, platform):
        regional = PLATFORMS.get(platform, "americas")
        ids = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/"
                       f"matches/by-puuid/{puuid}/ids?count=1") or []
        if not ids:
            return None
        m = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/"
                     f"matches/{ids[0]}")
        if not m:
            return None
        return match_summary(m, puuid, ids[0])

    async def fill_last_results(self):
        mudou = False
        for gid, cfg in self.reg.items():
            for pu, p in list(cfg.get("players", {}).items()):
                if p.get("last"):
                    continue
                try:
                    res = await asyncio.to_thread(self.last_match_of, pu,
                                                  p.get("platform", "br1"))
                except Exception as e:
                    print("last:", e)
                    continue
                if res:
                    p["last"] = res
                    mudou = True
        if mudou:
            save(self.reg)

    async def on_ready(self):
        await self.refresh_players()
        await self.fill_last_results()
        if not self.poll.is_running():
            self.poll.start()
        if not self.dl_poll.is_running():
            self.dl_poll.start()
        for guild in self.guilds:
            ch = self.get_channel(self.reg.get(str(guild.id), {}).get("channel") or 0)
            if ch:
                await self.recover_panel(str(guild.id), ch)
                await self.update_panel(str(guild.id), force=True)
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            except Exception as e:
                print("sync guild:", e)
        for guild in self.guilds:
            if not self.reg.get(str(guild.id), {}).get("channel"):
                ch = await self.ensure_channel(guild)
                if ch:
                    await self.update_panel(guild.id, force=True)
        for guild in self.guilds:
            try:
                dl_channel = await self.dl.ensure_channel(self, guild)
                if dl_channel:
                    await self.dl.recover_panel(self, str(guild.id), dl_channel)
                    await self.dl.update_panel(self, str(guild.id), force=True)
            except Exception as e:
                print("deadlock ready:", e)
        n = sum(len(c.get("players", {})) for c in self.reg.values())
        await self.set_presence()
        print(f"logado como {self.user} · {len(self.guilds)} servidor(es) · {n} jogadores")

    async def ensure_channel(self, guild):
        gid = str(guild.id)
        cfg = self.reg.setdefault(gid, {"channel": 0, "players": {}})
        ch = guild.get_channel(cfg.get("channel") or 0)
        if ch:
            return ch
        ch = discord.utils.get(guild.text_channels, name=CHANNEL_NAME)
        if not ch:
            cat = discord.utils.find(
                lambda c: "league" in c.name.lower() or "lol" in c.name.lower(),
                guild.categories)
            try:
                ch = await guild.create_text_channel(
                    CHANNEL_NAME, category=cat,
                    topic="Avisos de partida · /registrar Nick#TAG",
                    reason="canal de avisos do lol-live")
            except discord.Forbidden:
                print(f"sem permissao para criar canal em {guild.name}")
                return None
            except discord.HTTPException as e:
                print("erro ao criar canal:", e)
                return None
        cfg["channel"] = ch.id
        save(self.reg)
        if ch.category is None:
            cat = discord.utils.find(
                lambda c: "league" in c.name.lower() or "lol" in c.name.lower(),
                guild.categories)
            if cat:
                try:
                    await ch.edit(category=cat)
                except discord.HTTPException:
                    pass
        return ch

    TIER_ORDER = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM",
                  "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]

    def queue_ok(self, gid, game):
        q = self.reg.get(str(gid), {}).get("queues") or []
        return not q or game.get("gameQueueConfigId") in q

    HIST = ROOT / "data" / "history.json"

    def load_history(self):
        try:
            h = json.loads(self.HIST.read_text())
        except Exception:
            h = []
        now = time.time()
        h = [x for x in h if now - x.get("ended", 0) < 86400]
        return h

    def save_history(self):
        now = time.time()
        self.history = [x for x in self.history if now - x.get("ended", 0) < 86400]
        self.history = self.history[-40:]
        try:
            self.HIST.write_text(json.dumps(self.history))
        except Exception as e:
            print("history:", e)

    def role_scores(self, hist_role, tags, spells):
        sc = {r: 0.0 for r in ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")}
        if hist_role in sc:
            sc[hist_role] += 2.0
        t = set(tags)
        if "Marksman" in t:
            sc["BOTTOM"] += 2.0
        if "Support" in t:
            sc["UTILITY"] += 2.0
        if "Mage" in t:
            sc["MIDDLE"] += 1.5
        if "Assassin" in t:
            sc["MIDDLE"] += 1.0
            sc["JUNGLE"] += 0.5
        if "Tank" in t:
            sc["TOP"] += 1.0
            sc["UTILITY"] += 0.5
        if "Fighter" in t:
            sc["TOP"] += 1.5
            sc["JUNGLE"] += 0.5
        if 11 in spells:
            sc["JUNGLE"] += 3.0
        for sp in (7, 21, 1):
            if sp in spells:
                sc["BOTTOM"] += 2.0
        if 3 in spells:
            sc["UTILITY"] += 2.0
        for sp in (12, 14):
            if sp in spells:
                sc["TOP"] += 0.5
                sc["MIDDLE"] += 0.5
        return sc

    async def record_result(self, player, game, platform):
        pu = player["puuid"]
        champ = "?"
        me0 = next((x for x in game.get("participants", []) if x.get("puuid") == pu), None)
        if me0:
            champ = champion_name(me0.get("championId"))
        regional = PLATFORMS.get(platform, "americas")
        mid = f"{platform.upper()}_{game['gameId']}"
        for tent in range(8):
            if tent:
                await asyncio.sleep(25)
            try:
                m = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/"
                             f"matches/{mid}")
                if not m:
                    continue
                res = match_summary(m, pu, mid)
                if not res:
                    continue
                if not res.get("champ") or res["champ"] == "?":
                    res["champ"] = champ
                entry = dict(res)
                entry["riot"] = player["riot"]
                ja = next((h for h in self.history
                           if h.get("match") == mid
                           and h.get("riot") == player["riot"]), None)
                if ja:
                    ja.update(entry)
                else:
                    self.history.append(entry)
                gid = str(player.get("gid", ""))
                rp = (self.reg.get(gid, {}).get("players") or {}).get(pu)
                if rp is not None:
                    rp["last"] = res
                    save(self.reg)
                self.save_history()
                await self.update_panel(gid, force=True)
                print(f"resultado: {player['riot']} "
                      f"{'V' if res['win'] else 'D'} · {res['mode']}")
                return
            except Exception as e:
                print("record:", e)
        print(f"resultado nao encontrado: {player['riot']} ({mid})")

    def wr_text(self, entry):
        if not entry:
            return ""
        w = int(entry.get("wins", 0))
        l = int(entry.get("losses", 0))
        if w + l == 0:
            return ""
        return f" · {100 * w / (w + l):.1f}% WR".replace(".", ",")

    def rank_score(self, entry):
        if not entry:
            return -1
        t = entry.get("tier", "").upper()
        tier = self.TIER_ORDER.index(t) if t in self.TIER_ORDER else 0
        div = {"IV": 1, "III": 2, "II": 3, "I": 4}.get(entry.get("rank", ""), 0)
        return tier * 10000 + div * 1000 + int(entry.get("leaguePoints", 0))

    async def panel_embed(self, gid):
        cfg = self.reg.get(gid, {})
        players = list(cfg.get("players", {}).values())
        rows = []
        for p in players:
            entry = await asyncio.to_thread(self.rank_of, p["puuid"],
                                            p.get("platform", "br1"))
            rows.append((self.rank_score(entry), p, entry))
        rows.sort(key=lambda r: -r[0])
        linhas = []
        info_linhas = []
        for i, (score, p, entry) in enumerate(rows, 1):
            g = self.games.get(p["puuid"])
            extra = ""
            if g:
                me = next((x for x in g["participants"]
                           if x.get("puuid") == p["puuid"]), None)
                modo = queue_label(g.get("gameQueueConfigId"), g.get("gameMode"))
                extra = (f" 🔴 {champion_name(me['championId']) if me else 'em partida'}"
                         f" · {modo}")
            linhas.append(f"`{i:02d}` **{p['riot']}** · {render.rank_text(entry)}"
                          f"{self.wr_text(entry)}{extra}")
            last = p.get("last")
            if not last:
                last = next((x for x in sorted(
                    self.history, key=lambda z: z.get("ended", 0),
                    reverse=True) if x.get("riot") == p.get("riot")), None)
            if last and last.get("champ"):
                marca = "🟢" if last.get("win") else "🔴"
                partes = [f"{marca} {last.get('champ', '?')} "
                          f"{last.get('k', 0)}/{last.get('d', 0)}/{last.get('a', 0)}"]
                if last.get("csmin"):
                    partes.append(f"{str(last['csmin']).replace('.', ',')} CS/min")
                if last.get("mode"):
                    partes.append(str(last["mode"]))
                info_linhas.append(f"**{p['riot']}** · " + " · ".join(partes))
        emb = discord.Embed(
            timestamp=discord.utils.utcnow(),
            title="Jogadores vigiados",
            description="\n".join(linhas) or "Ninguém cadastrado.\nUse `/registrar Nick#TAG`.",
            color=ACCENT)
        if info_linhas:
            info_txt = "\n".join(info_linhas)
            if len(info_txt) > 1024:
                info_txt = info_txt[:1020].rsplit("\n", 1)[0]
            emb.add_field(name="Última partida de cada jogador",
                          value=info_txt, inline=False)
        filas = cfg.get("queues") or []
        f_txt = ", ".join(str(q) for q in filas) if filas else "todas"
        agora = time.time()
        hist = [x for x in self.history if agora - x.get("ended", 0) < 86400]
        if hist:
            lh = []
            for h in sorted(hist, key=lambda x: x["ended"], reverse=True)[:8]:
                marca = "🟢" if h["win"] else "🔴"
                hora = time.strftime("%H:%M", time.localtime(h["ended"]))
                linha = (f"{marca} `{hora}` **{h['riot']}** · {h['champ']} · "
                         f"{h['k']}/{h['d']}/{h['a']}")
                if h.get("mode"):
                    linha += f" · {h['mode']}"
                lh.append(linha)
            emb.add_field(name="Últimas 24 h", value="\n".join(lh), inline=False)
        emb.add_field(
            name="Comandos",
            value=("`/registrar` · `/remover` · `/filas` · `/lista` · "
                   "`/lol historico` · `/verificar`"),
            inline=False)
        emb.set_footer(text=f"{len(players)} jogador(es) · rankeado por elo de solo queue"
                            f" · filas: {f_txt}")
        return emb

    async def update_panel(self, gid, force=False):
        gid = str(gid)
        cfg = self.reg.get(gid)
        if not cfg:
            return
        ch = self.get_channel(cfg.get("channel") or 0)
        if not ch:
            return
        msg = self.panels.get(gid)
        now = time.monotonic()
        if not force and msg and now - self.last_repost.get(gid, 0) < STICKY_MIN_INTERVAL:
            return
        emb = await self.panel_embed(gid)
        if msg:
            try:
                await msg.edit(embed=emb, attachments=[])
                self.last_repost[gid] = now
                return
            except discord.HTTPException as e:
                print("erro ao editar painel:", e)
        new = await ch.send(embed=emb)
        self.panels[gid] = new
        self.last_repost[gid] = now
        if msg:
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

    async def send_notice(self, gid, plist, game, edit=None):
        gid = str(gid)
        cfg = self.reg.get(gid)
        ch = self.get_channel(cfg.get("channel") or 0) if cfg else None
        if not ch:
            return None
        gkey = game["gameId"]
        focus = [p["puuid"] for p in plist]
        team = await self.enrich(game, plist[0].get("platform", "br1"), focus)
        buf = await asyncio.to_thread(styles.build_strip, team)
        link = spectate_link(game, plist[0].get("platform", "br1"))
        fila = queue_label(game.get("gameQueueConfigId"), game.get("gameMode"))
        mins = game.get("gameLength", 0) // 60
        linhas = []
        for tid in (100, 200):
            for t in render.by_role(team, tid):
                marca = "🔴" if t.get("watched") else "⚪"
                role = ROLES.get(t.get("role", ""), "")
                linha = f"{marca} **{t['champ']}** · {t['player']}"
                if role:
                    linha += f" · {role}"
                if t.get("watched") and t.get("last", {}).get("k") is not None:
                    lt = t["last"]
                    linha += (f"\n   última: {lt['k']}/{lt['d']}/{lt['a']}"
                              f" · {lt['csmin']} CS/min")
                linhas.append(linha)
            if tid == 100:
                linhas.append("")
        if len(plist) == 1:
            titulo = f"**{plist[0]['riot']}** entrou em partida"
        else:
            titulo = f"**{len(plist)} vigiados na mesma partida**"
        corpo = "\n".join(linhas) + f"\n{fila} · {mins} min"
        if link:
            corpo += f"\n`{link}`"
        texto = titulo + "\n" + corpo
        try:
            att = [discord.File(buf, "faixa.png")]
            if edit is not None:
                await edit.edit(content=texto, embed=None, attachments=att)
                msg = edit
            else:
                msg = await ch.send(content=texto, files=att)
            self.notices.setdefault(gid, {})[gkey] = {
                "msg": msg, "players": set(focus)}
            return msg
        except discord.HTTPException as e:
            print("erro ao enviar aviso:", e)
            return None

    async def drop_notice(self, gid, game_id):
        gid = str(gid)
        cfg = self.reg.get(gid)
        ch = self.get_channel(cfg.get("channel") or 0) if cfg else None
        entry = self.notices.get(gid, {}).pop(game_id, None)
        if ch and entry:
            try:
                await entry["msg"].delete()
            except discord.HTTPException:
                pass

    async def sync_notices(self, gid):
        gid = str(gid)
        cfg = self.reg.get(gid, {})
        live = {}
        for p in cfg.get("players", {}).values():
            g = self.games.get(p["puuid"])
            if g and self.queue_ok(gid, g):
                live.setdefault(g["gameId"], []).append(p)
        cur = self.notices.setdefault(gid, {})
        for gkey in list(cur):
            if gkey not in live:
                await self.drop_notice(gid, gkey)
        for gkey, plist in live.items():
            entry = cur.get(gkey)
            pset = {p["puuid"] for p in plist}
            if entry and entry.get("players") == pset:
                continue
            await self.send_notice(gid, plist, self.games[plist[0]["puuid"]],
                                   edit=(entry or {}).get("msg"))

    async def move_panel(self, gid):
        gid = str(gid)
        cfg = self.reg.get(gid)
        if not cfg:
            return
        ch = self.get_channel(cfg.get("channel") or 0)
        if not ch:
            return
        old = self.panels.get(gid)
        emb = await self.panel_embed(gid)
        new = await ch.send(embed=emb)
        self.panels[gid] = new
        self.last_repost[gid] = time.monotonic()
        if old:
            try:
                await old.delete()
            except discord.HTTPException:
                pass

    async def recover_panel(self, gid, ch):
        try:
            async for m in ch.history(limit=50):
                if m.author.id != self.user.id:
                    continue
                e = m.embeds[0] if m.embeds else None
                titulo = (e.title or "") if e else ""
                if titulo in ("Jogadores vigiados", "Partidas ao vivo"):
                    if not self.panels.get(str(gid)):
                        self.panels[str(gid)] = m
                elif (m.attachments or "entrou em partida" in titulo
                      or "na mesma partida" in titulo):
                    try:
                        await m.delete()
                    except discord.HTTPException:
                        pass
        except discord.HTTPException:
            pass

    def schedule_sticky(self, gid):
        gid = str(gid)
        task = self.sticky_tasks.get(gid)
        if task and not task.done():
            return

        async def run():
            try:
                await asyncio.sleep(STICKY_DELAY)
                await self.move_panel(gid)
            except Exception as e:
                print("sticky:", e)
            finally:
                self.sticky_tasks.pop(gid, None)

        self.sticky_tasks[gid] = asyncio.create_task(run())

    async def on_message(self, msg):
        if msg.author.bot or not msg.guild:
            return
        cfg = self.reg.get(str(msg.guild.id))
        if cfg and cfg.get("channel") == msg.channel.id:
            self.schedule_sticky(msg.guild.id)
        if self.dl.is_channel(msg.channel.id):
            self.dl.schedule_sticky(self, msg.guild.id)

    async def set_presence(self):
        total = sum(len(c.get("players", {})) for c in self.reg.values())
        vivos = []
        for cfg in self.reg.values():
            for p in cfg.get("players", {}).values():
                g = self.games.get(p["puuid"])
                if g:
                    vivos.append((p, g))
        if len(vivos) == 1:
            p, g = vivos[0]
            me = next((x for x in g["participants"]
                       if x.get("puuid") == p["puuid"]), None)
            champ = champion_name(me["championId"]) if me else ""
            mins = g.get("gameLength", 0) // 60
            nick = p["riot"].split("#")[0]
            modo = queue_label(g.get("gameQueueConfigId"), g.get("gameMode"))
            nome = f"{nick} · {champ} · {modo} · {mins} min"
        elif len(vivos) > 1:
            nome = f"{len(vivos)} em partida"
        else:
            nome = f"{total} jogador(es)"
        await self.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name=nome[:128]))

    def rank_of(self, puuid, platform):
        hit = self.ranks.get(puuid)
        if hit and time.monotonic() - hit[1] < 1800:
            return hit[0]
        try:
            data = riot_get(f"https://{platform}.api.riotgames.com/lol/league/v4/"
                            f"entries/by-puuid/{puuid}") or []
        except Exception:
            data = []
        solo = next((e for e in data if e.get("queueType") == "RANKED_SOLO_5x5"), None)
        self.ranks[puuid] = (solo, time.monotonic())
        return solo

    def role_of(self, puuid, platform="br1"):
        hit = self.roles.get(puuid)
        if hit and time.monotonic() - hit[1] < 6 * 3600:
            return hit[0]
        regional = PLATFORMS.get(platform, "americas")
        dados = {"role": "", "k": 0, "d": 0, "a": 0, "csmin": 0.0}
        votos = {}
        try:
            ids = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/"
                           f"matches/by-puuid/{puuid}/ids?count=5&queue=420") or []
            for mid in ids:
                m = riot_get(f"https://{regional}.api.riotgames.com/lol/match/v5/"
                             f"matches/{mid}")
                if not m:
                    continue
                info = m["info"]
                me = next((x for x in info["participants"] if x["puuid"] == puuid), None)
                if not me:
                    continue
                if not dados["k"] and not dados["d"]:
                    mins = max(1, info["gameDuration"] / 60)
                    cs = me["totalMinionsKilled"] + me.get("neutralMinionsKilled", 0)
                    dados.update({"k": me["kills"], "d": me["deaths"], "a": me["assists"],
                                  "csmin": round(cs / mins, 1)})
                pos = me.get("teamPosition") or ""
                if pos:
                    votos[pos] = votos.get(pos, 0) + 1
                if sum(votos.values()) >= 3:
                    break
            if votos:
                dados["role"] = max(votos, key=votos.get)
        except Exception as e:
            print("role:", e)
        self.roles[puuid] = (dados, time.monotonic())
        return dados

    async def enrich(self, game, platform, focus=None):
        focus = set(focus or ())
        out = []
        for p in game["participants"]:
            pu = p["puuid"]
            riot = p.get("riotId") or self.names.get(pu)
            if not riot:
                riot = await asyncio.to_thread(account_name, pu, platform)
            self.names[pu] = riot
            entry = await asyncio.to_thread(self.rank_of, pu, platform)
            info = await asyncio.to_thread(self.role_of, pu, platform)
            hist = info.get("role", "")
            spells = {p.get("spell1Id"), p.get("spell2Id")}
            tags = render.champion_tags(p["championId"])
            out.append({"teamId": p["teamId"], "championId": p["championId"],
                        "player": riot, "champ": champion_name(p["championId"]),
                        "role": hist, "watched": pu in focus,
                        "last": info, "elo": render.rank_text(entry),
                        "_sc": self.role_scores(hist, tags, spells)})
        roles5 = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
        for tid in (100, 200):
            idx = [i for i, x in enumerate(out) if x["teamId"] == tid]
            if len(idx) == 5:
                best = max(itertools.permutations(roles5),
                           key=lambda perm: sum(out[idx[k]]["_sc"][perm[k]] for k in range(5)))
                for k, i in enumerate(idx):
                    out[i]["role"] = best[k]
        for x in out:
            x.pop("_sc", None)
        return out

    async def check_all(self):
        if not self.reg:
            return
        mudou = False
        tocados = set()
        for gid, cfg in list(self.reg.items()):
            if not self.get_channel(cfg.get("channel") or 0):
                continue
            for puuid, p in list(cfg.get("players", {}).items()):
                try:
                    game = await asyncio.to_thread(live_game, puuid,
                                                   p.get("platform", "br1"))
                except Exception as e:
                    print("erro spectator:", e)
                    continue
                antes = self.games.get(puuid)
                novo = game["gameId"] if game else None
                antigo = antes["gameId"] if antes else None
                if novo == antigo:
                    continue
                self.games[puuid] = game
                if game:
                    self.teams.pop(novo, None)
                elif antigo:
                    pp = dict(p)
                    pp["gid"] = gid
                    asyncio.create_task(self.record_result(pp, antes, p.get("platform", "br1")))
                    self.teams.pop(antigo, None)
                mudou = True
                tocados.add(gid)
                await asyncio.sleep(1)
            if gid in tocados:
                await self.sync_notices(gid)
        if mudou:
            await self.set_presence()
            for gid in tocados:
                await self.update_panel(gid, force=True)

    @tasks.loop(seconds=45)
    async def poll(self):
        try:
            await self.check_all()
        except Exception as e:
            print("poll/check:", repr(e))
        try:
            await self.set_presence()
        except Exception as e:
            print("poll/presence:", repr(e))

    @poll.error
    async def poll_error(self, exc):
        print("loop poll caiu:", repr(exc), "· reiniciando em 5s")
        await asyncio.sleep(5)
        self.poll.restart()

    @tasks.loop(seconds=60)
    async def dl_poll(self):
        try:
            await self.dl.check_all(self)
        except Exception as e:
            print("dl_poll/check:", repr(e))

    @dl_poll.error
    async def dl_poll_error(self, exc):
        print("loop dl_poll caiu:", repr(exc), "· reiniciando em 5s")
        await asyncio.sleep(5)
        self.dl_poll.restart()

    def build_embed(self, player, game):
        platform = player.get("platform", "br1")
        me = next((x for x in game["participants"]
                   if x.get("puuid") == player["puuid"]), None)
        champ = champion_name(me["championId"]) if me else "?"
        role = ROLES.get((me or {}).get("teamPosition", ""), "")
        mins = game.get("gameLength", 0) // 60
        embed = discord.Embed(
            timestamp=discord.utils.utcnow(),
            title=f"{player['riot']} entrou em partida",
            description=f"**{champ}**" + (f" · {role}" if role else "") +
                        f"\n{queue_label(game.get('gameQueueConfigId'), game.get('gameMode'))}"
                        f" · {mins} min de jogo",
            color=ACCENT)
        link = spectate_link(game, platform)
        if link:
            embed.add_field(name="Assistir", value=f"```{link}```", inline=False)
            embed.set_footer(text="abre o cliente do LoL · precisa de espectador habilitado")
        else:
            embed.set_footer(text="sem encryptionKey nesta partida")
        return embed


bot = Client()


@bot.tree.error
async def on_app_command_error(inter: discord.Interaction, error):
    print(f"ERRO no comando {inter.command.name if inter.command else '?'}: {error!r}")
    msg = f"erro: {error}"
    try:
        if inter.response.is_done():
            await inter.followup.send(msg, ephemeral=True)
        else:
            await inter.response.send_message(msg, ephemeral=True)
    except Exception:
        pass


@bot.tree.command(name="canal", description="Cria ou define o canal dos avisos")
@app_commands.describe(canal="Canal de texto (vazio = cria #partidas)")
@app_commands.checks.has_permissions(manage_guild=True)
async def canal(inter: discord.Interaction, canal: discord.TextChannel = None):
    print(f"comando /canal de {inter.user} em {inter.guild}")
    gid = str(inter.guild_id)
    cfg = bot.reg.setdefault(gid, {"channel": 0, "players": {}})
    if canal is None:
        canal = await bot.ensure_channel(inter.guild)
        if not canal:
            await inter.response.send_message(
                "não tenho permissão de **Gerenciar Canais** para criar #partidas.\n"
                "Reautorize com o link de convite novo ou use `/canal #algum-canal`.",
                ephemeral=True)
            return
    cfg["channel"] = canal.id
    save(bot.reg)
    await bot.update_panel(gid, force=True)
    await inter.response.send_message(f"avisos vão para {canal.mention}", ephemeral=True)


@bot.tree.command(name="registrar", description="Adiciona um jogador para vigiar")
@app_commands.describe(riot_id="Nick#TAG", plataforma="br1, na1, euw1...")
async def registrar(inter: discord.Interaction, riot_id: str, plataforma: str = "br1"):
    print(f"comando /registrar de {inter.user}: {riot_id} ({plataforma})")
    if "#" not in riot_id:
        await inter.response.send_message("use o formato Nick#TAG", ephemeral=True)
        return
    await inter.response.defer(ephemeral=True)
    name, tag = riot_id.rsplit("#", 1)
    try:
        acc = await asyncio.to_thread(account_by_id, name.strip(), tag.strip(),
                                      plataforma.lower())
    except Exception as e:
        await inter.followup.send(f"erro: {e}", ephemeral=True)
        return
    if not acc:
        await inter.followup.send("conta não encontrada nessa plataforma", ephemeral=True)
        return
    gid = str(inter.guild_id)
    cfg = bot.reg.setdefault(gid, {"channel": 0, "players": {}})
    cfg["players"][acc["puuid"]] = {
        "riot": f"{acc['gameName']}#{acc['tagLine']}",
        "puuid": acc["puuid"], "platform": plataforma.lower(),
    }
    try:
        res = await asyncio.to_thread(bot.last_match_of, acc["puuid"],
                                      plataforma.lower())
        if res:
            cfg["players"][acc["puuid"]]["last"] = res
    except Exception as e:
        print("registrar last:", e)
    save(bot.reg)
    if not cfg.get("channel"):
        await bot.ensure_channel(inter.guild)
    await bot.update_panel(gid, force=True)
    await bot.set_presence()
    game = await asyncio.to_thread(live_game, acc["puuid"], plataforma.lower())
    estado = "em partida agora" if game else "fora de partida"
    await inter.followup.send(
        f"vigiando **{acc['gameName']}#{acc['tagLine']}** ({plataforma.upper()}) · {estado}",
        ephemeral=True)


@bot.tree.command(name="remover", description="Para de vigiar um jogador")
async def remover(inter: discord.Interaction, riot_id: str):
    gid = str(inter.guild_id)
    cfg = bot.reg.get(gid, {"players": {}})
    alvo = riot_id.lower()
    for pu, p in list(cfg.get("players", {}).items()):
        if p["riot"].lower() == alvo:
            del cfg["players"][pu]
            bot.games.pop(pu, None)
            save(bot.reg)
            await bot.update_panel(gid, force=True)
            await bot.set_presence()
            await inter.response.send_message(f"removido: {p['riot']}", ephemeral=True)
            return
    await inter.response.send_message("não achei esse nick na lista", ephemeral=True)


@bot.tree.command(name="filas", description="Quais filas geram aviso (padrao: todas)")
@app_commands.describe(filas="todas ou ids separados por virgula: 420 solo, 440 flex, 450 ARAM, 400 normal")
async def filas(inter: discord.Interaction, filas: str = "todas"):
    gid = str(inter.guild_id)
    cfg = bot.reg.setdefault(gid, {"channel": 0, "players": {}})
    txt = (filas or "").strip().lower()
    if txt in ("", "todas", "all"):
        cfg["queues"] = []
    else:
        try:
            cfg["queues"] = [int(x) for x in txt.replace(" ", "").split(",") if x]
        except ValueError:
            await inter.response.send_message("use ids separados por virgula ou 'todas'",
                                              ephemeral=True)
            return
    save(bot.reg)
    await bot.sync_notices(gid)
    await bot.update_panel(gid, force=True)
    atual = ", ".join(str(q) for q in cfg["queues"]) if cfg["queues"] else "todas"
    await inter.response.send_message(f"filas com aviso: {atual}", ephemeral=True)


@bot.tree.command(name="lista", description="Mostra os jogadores vigiados")
async def lista(inter: discord.Interaction):
    cfg = bot.reg.get(str(inter.guild_id), {"players": {}})
    pl = cfg.get("players", {})
    if not pl:
        await inter.response.send_message("ninguém cadastrado ainda", ephemeral=True)
        return
    linhas = []
    for p in pl.values():
        g = bot.games.get(p["puuid"])
        if g:
            modo = queue_label(g.get("gameQueueConfigId"), g.get("gameMode"))
            estado = f"🔴 em partida · {modo}"
        else:
            estado = "⚪ fora"
        linhas.append(f"{estado} · {p['riot']} ({p['platform'].upper()})")
    await inter.response.send_message("\n".join(linhas), ephemeral=True)


@bot.tree.command(name="painel", description="Reposta o painel no fim do canal")
async def painel(inter: discord.Interaction):
    await inter.response.defer(ephemeral=True)
    await bot.update_panel(str(inter.guild_id), force=True)
    await inter.followup.send("painel atualizado", ephemeral=True)


@bot.tree.command(name="verificar", description="Força uma checagem agora")
async def verificar(inter: discord.Interaction):
    await inter.response.defer(ephemeral=True)
    await bot.check_all()
    await inter.followup.send("checagem feita", ephemeral=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="[%(asctime)s] [%(levelname)-7s] %(name)s: %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    if not TOKEN:
        raise SystemExit("defina DISCORD_TOKEN ou escreva em ~/.config/lol-live/key")
    if not RIOT_KEY:
        raise SystemExit("defina RIOT_API_KEY ou escreva em ~/.config/lol-analise/key")
    bot.run(TOKEN)
