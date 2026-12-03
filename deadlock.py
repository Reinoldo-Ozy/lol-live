import asyncio
import io
import json
import re
import time
from pathlib import Path

import discord
import requests
from discord import app_commands
from PIL import Image, ImageDraw

import render

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
REG = DATA / "deadlock.json"
HIST = DATA / "deadlock_history.json"
ICONS = DATA / "icons" / "deadlock"
ICONS.mkdir(parents=True, exist_ok=True)

BASE = "https://api.deadlock-api.com"
CHANNEL_NAME = "partidas-deadlock"
ACCENT = 0xE8B44A
AMBER = (232, 180, 74)
SAPPHIRE = (91, 140, 255)
HIST_INTERVAL = 180
LIVE_REFRESH = 120
MODE_NAMES = {"ranked": "rankeada", "normal": "normal", "street": "street brawl"}
STEAM_BASE = 76561197960265728


def _get(path, params=None, timeout=25):
    for attempt in range(3):
        try:
            r = requests.get(BASE + path, params=params, timeout=timeout)
        except requests.RequestException as e:
            if attempt == 2:
                print(f"deadlock {path}: {e}")
                return None
            time.sleep(1 + attempt)
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code == 404:
            return None
        if r.status_code == 429:
            time.sleep(float(r.headers.get("Retry-After", 3)) + 1)
            continue
        if r.status_code in (502, 503, 504):
            if attempt == 2:
                return None
            time.sleep(2 + attempt)
            continue
        print(f"deadlock {path}: HTTP {r.status_code}")
        return None
    return None


def load_reg():
    try:
        return json.loads(REG.read_text())
    except Exception:
        return {}


def save_reg():
    DATA.mkdir(parents=True, exist_ok=True)
    REG.write_text(json.dumps(TRACKER.reg, indent=2, ensure_ascii=False))


def load_hist():
    try:
        h = json.loads(HIST.read_text())
    except Exception:
        h = []
    now = time.time()
    return [x for x in h if now - x.get("ended", 0) < 86400][-80:]


def save_hist():
    DATA.mkdir(parents=True, exist_ok=True)
    now = time.time()
    hist = [x for x in TRACKER.history if now - x.get("ended", 0) < 86400][-80:]
    TRACKER.history = hist
    HIST.write_text(json.dumps(hist, ensure_ascii=False))


_assets = {"heroes": {}, "ranks": {}}


def assets():
    if not _assets["heroes"]:
        heroes = _get("/v1/assets/heroes") or []
        if heroes:
            _assets["heroes"] = {int(h["id"]): h for h in heroes}
    if not _assets["ranks"]:
        ranks = _get("/v1/assets/ranks") or []
        if ranks:
            _assets["ranks"] = {int(r["tier"]): r for r in ranks}
    return _assets


def hero_name(hero_id):
    h = assets()["heroes"].get(int(hero_id or 0))
    return (h.get("name") or h.get("search_name") or "?") if h else "?"


def hero_icon(hero_id):
    hid = int(hero_id or 0)
    h = assets()["heroes"].get(hid)
    if not h:
        return None
    url = (h.get("images") or {}).get("icon_image_small")
    if not url:
        url = (h.get("images") or {}).get("icon_hero_card")
    if not url:
        return None
    f = ICONS / f"{hid}.png"
    if not f.exists():
        try:
            r = requests.get(url, timeout=20)
            if r.status_code == 200:
                f.write_bytes(r.content)
        except requests.RequestException:
            pass
    if f.exists():
        try:
            return Image.open(f).convert("RGBA")
        except Exception:
            return None
    return None


def rank_name(badge):
    b = int(badge or 0)
    if b <= 0:
        return "Sem elo"
    tier, sub = divmod(b, 10)
    data = assets()["ranks"].get(tier) or {}
    name = data.get("name") or f"Tier {tier}"
    return f"{name} {sub}" if sub else name


def rank_color(badge):
    b = int(badge or 0)
    if b <= 0:
        return render.DIM
    tier = b // 10
    data = assets()["ranks"].get(tier) or {}
    color = data.get("color") or ""
    if len(color) == 7 and color.startswith("#"):
        try:
            return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            pass
    return render.DIM


def mode_label(match_mode, game_mode):
    mm = int(match_mode or 0)
    gm = int(game_mode or 0)
    if gm == 4:
        return "Street Brawl"
    if gm == 2:
        return "Explore NYC"
    if mm == 4:
        return "Ranqueada"
    if mm == 1:
        return "Normal"
    return f"Modo {mm}/{gm}"


def mode_tokens(match_mode, game_mode):
    mm = int(match_mode or 0)
    gm = int(game_mode or 0)
    out = []
    if mm == 4:
        out.append("ranked")
    if gm == 4:
        out.append("street")
    elif gm == 1:
        out.append("normal")
    return out


_profiles = {}


def profiles(account_ids):
    now = time.time()
    out = {}
    missing = []
    for aid in account_ids:
        aid = int(aid)
        hit = _profiles.get(aid)
        if hit and now - hit[1] < 1800:
            out[aid] = hit[0]
        else:
            missing.append(aid)
    for i in range(0, len(missing), 1000):
        chunk = missing[i:i + 1000]
        data = _get("/v1/players/steam",
                    [("account_ids", aid) for aid in chunk]) or []
        for p in data:
            aid = int(p["account_id"])
            out[aid] = p
            _profiles[aid] = (p, now)
    return out


_ranks = {}


def ranks(account_ids):
    now = time.time()
    out = {}
    missing = []
    for aid in account_ids:
        aid = int(aid)
        hit = _ranks.get(aid)
        if hit and now - hit[1] < 1800:
            out[aid] = hit[0]
        else:
            missing.append(aid)
    for i in range(0, len(missing), 1000):
        chunk = missing[i:i + 1000]
        data = _get("/v1/players/rank",
                    [("account_ids", aid) for aid in chunk]) or []
        for p in data:
            aid = int(p["account_id"])
            out[aid] = p
            _ranks[aid] = (p, now)
    return out


def active_matches(account_ids):
    ids = [int(a) for a in account_ids]
    out = []
    seen = set()
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        data = _get("/v1/matches/active",
                    [("account_ids", aid) for aid in chunk]) or []
        for m in data:
            mid = m.get("match_id")
            if mid in seen:
                continue
            seen.add(mid)
            out.append(m)
    return out


def match_history(account_id):
    return _get(f"/v1/players/{int(account_id)}/match-history") or []


def match_metadata(match_id):
    return _get(f"/v1/matches/{int(match_id)}/metadata")


def fmt_k(n):
    n = float(n or 0)
    if abs(n) >= 1000:
        return f"{n / 1000:.1f}k"
    return f"{int(n)}"


def fmt_dur(secs):
    secs = max(0, int(secs or 0))
    return f"{secs // 60}:{secs % 60:02d}"


def match_win(m):
    outcome = m.get("player_match_outcome")
    if outcome in (1, 2):
        return outcome == 1
    team = m.get("player_team")
    result = m.get("match_result")
    if team is not None and result is not None:
        return int(team) == int(result)
    return bool(result)


def team_net_worth(match):
    nw0 = match.get("net_worth_team_0")
    nw1 = match.get("net_worth_team_1")
    if nw0 is None or nw1 is None:
        stats = {int(t.get("team") or 0): t.get("net_worth")
                 for t in (match.get("team_stats") or [])}
        if nw0 is None:
            nw0 = stats.get(0)
        if nw1 is None:
            nw1 = stats.get(1)
    return nw0, nw1


def vanity_to_id(vanity):
    try:
        vanity = requests.utils.quote(vanity, safe="")
        r = requests.get(f"https://steamcommunity.com/id/{vanity}/?xml=1", timeout=15)
        if r.status_code != 200:
            return None
        m = re.search(r"<steamID64>(\d+)</steamID64>", r.text)
        return int(m.group(1)) - STEAM_BASE if m else None
    except (requests.RequestException, ValueError):
        return None


def to_account_id(text):
    text = text.strip()
    m = re.search(r"/profiles/(\d{17})", text)
    if m:
        return int(m.group(1)) - STEAM_BASE
    m = re.search(r"/id/([^/?#\s]+)", text)
    if m:
        return vanity_to_id(m.group(1))
    if re.fullmatch(r"\d{17}", text):
        return int(text) - STEAM_BASE
    if re.fullmatch(r"\d{1,10}", text):
        return int(text)
    m = re.fullmatch(r"STEAM_(\d):(\d):(\d+)", text, re.I)
    if m:
        return int(m.group(3)) * 2 + int(m.group(1))
    m = re.fullmatch(r"\[U:1:(\d+)\]", text)
    if m:
        return int(m.group(1))
    return None


def search_players(text):
    return _get("/v1/players/steam-search", {
        "search_query": text,
        "limit": 10,
        "min_matches_played_last_30d": 0,
        "min_last_team_avg_badge": 0,
    }) or []


def build_strip(players, header, watched):
    width = 430
    pad = 8
    col_w = (width - pad * 3) // 2
    row_h = 32
    top = 56
    height = top + row_h * 6 + 8
    img = Image.new("RGB", (width, height), render.BG)
    d = ImageDraw.Draw(img)
    f_title = render.font(render.F_BOLD, 13)
    f_sub = render.font(render.F_REG, 9)
    f_team = render.font(render.F_BOLD, 8)
    f_hero = render.font(render.F_BOLD, 11)
    f_name = render.font(render.F_REG, 9)
    f_rank = render.font(render.F_MONO, 8)
    d.text((pad, 8), header["title"], font=f_title, fill=render.INK)
    d.text((pad, 24), render.fit(d, header["sub"], f_sub, width - pad * 2),
           font=f_sub, fill=render.MUT)
    d.line([(pad, 41), (width - pad, 41)], fill=(40, 42, 46), width=1)
    for team, label in ((0, "AMBER HAND"), (1, "SAPPHIRE FLAME")):
        x0 = pad + team * (col_w + pad)
        color = AMBER if team == 0 else SAPPHIRE
        d.text((x0, 44), label, font=f_team, fill=color)
        rows = [p for p in players if p["team"] == team]
        rows.sort(key=lambda p: p["hero"].lower())
        for i, p in enumerate(rows[:6]):
            y = top + i * row_h
            if p.get("watched"):
                d.rectangle([x0, y + 2, x0 + 3, y + 28], fill=render.ACC)
            icon = hero_icon(p.get("hero_id"))
            if icon:
                icon = icon.resize((24, 24), Image.LANCZOS)
                img.paste(icon, (x0 + 7, y + 4), icon)
            else:
                d.rectangle([x0 + 7, y + 4, x0 + 31, y + 28], outline=color)
            tx = x0 + 35
            d.text((tx, y + 2),
                   render.fit(d, p["hero"], f_hero, col_w - 42),
                   font=f_hero,
                   fill=render.ACC if p.get("watched") else render.INK)
            d.text((tx, y + 16),
                   render.fit(d, p["name"], f_name, col_w - 82),
                   font=f_name, fill=render.MUT)
            d.text((x0 + col_w - 2, y + 16), p["rank"], font=f_rank,
                   fill=rank_color(p.get("badge")), anchor="ra")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def compose_notice(match, entries):
    focus = {aid for aid, _, _ in entries}
    ids = [int(p["account_id"]) for p in match.get("players", [])]
    profs = profiles(ids)
    rks = ranks(ids)
    players = []
    for pl in match.get("players", []):
        aid = int(pl["account_id"])
        hid = int(pl.get("hero_id") or 0)
        prof = profs.get(aid) or {}
        rk = rks.get(aid) or {}
        players.append({
            "team": int(pl.get("team") or 0),
            "hero_id": hid,
            "hero": hero_name(hid),
            "name": prof.get("personaname") or f"#{aid}",
            "rank": rank_name(rk.get("badge")),
            "badge": int(rk.get("badge") or 0),
            "watched": aid in focus,
        })
    secs = match.get("duration_s")
    if secs is None:
        secs = max(0.0, time.time() - float(match.get("start_time") or time.time()))
    mins = int(secs // 60)
    sub = f"{mode_label(match.get('match_mode'), match.get('game_mode'))} · {mins} min"
    nw0, nw1 = team_net_worth(match)
    if nw0 is not None and nw1 is not None:
        lead = nw0 - nw1
        side = "Amber" if lead >= 0 else "Sapphire"
        sub += (f" · {fmt_k(nw0)} x {fmt_k(nw1)}"
                f" ({side} +{fmt_k(abs(lead))})")
    if int(match.get("game_mode") or 0) == 4:
        rounds = {int(t.get("team") or 0): t.get("brawl_score")
                  for t in (match.get("team_stats") or [])}
        if rounds.get(0) is not None:
            sub += f" · rounds {rounds.get(0)}x{rounds.get(1)}"
    slots = match.get("open_spectator_slots")
    if slots is not None:
        sub += f" · {slots} vagas"
    spect = match.get("spectators")
    if spect:
        sub += f" · {spect} assistindo"
    buf = build_strip(players, {"title": "Partida Deadlock", "sub": sub}, focus)
    names = []
    for aid, p, _ in entries:
        name = p.get("name") or f"#{aid}"
        if name not in names:
            names.append(name)
    if len(names) == 1:
        titulo = f"**{names[0]}** entrou em partida"
    else:
        titulo = f"**{len(names)} vigiados na mesma partida**"
    linhas = []
    for aid, p, _ in entries:
        me = next((x for x in match.get("players", [])
                   if int(x["account_id"]) == aid), None)
        hero = hero_name(me.get("hero_id")) if me else "?"
        team = "Amber" if me and int(me.get("team") or 0) == 0 else "Sapphire"
        linhas.append(f"**{p.get('name') or f'#{aid}'}** · {hero} · {team}")
    corpo = "\n".join(linhas) + f"\n{sub}"
    return titulo + "\n" + corpo, buf


def build_history_embed(name, matches):
    linhas = []
    for i, m in enumerate(matches, 1):
        win = match_win(m)
        when = time.strftime("%d/%m %H:%M",
                             time.localtime(float(m.get("start_time") or 0)))
        hero = hero_name(m.get("hero_id"))
        dur = int((m.get("match_duration_s") or 0) // 60)
        mode = mode_label(m.get("match_mode"), m.get("game_mode"))
        linhas.append(
            f"`{i:02d}` {'🟢' if win else '🔴'} `{when}` **{hero}** · "
            f"{m.get('player_kills', 0)}/{m.get('player_deaths', 0)}/"
            f"{m.get('player_assists', 0)} · {dur}min · {mode}")
    emb = discord.Embed(
        title=f"Histórico · {name}",
        description="\n".join(linhas) or "Sem partidas recentes.",
        color=ACCENT,
        timestamp=discord.utils.utcnow())
    emb.set_footer(text="Escolha uma partida no menu para ver a análise completa.")
    return emb


def build_analysis_embed(match, match_id, account_id, name):
    info = (match or {}).get("match_info") or {}
    players = info.get("players") or []
    me = next((p for p in players
               if int(p.get("account_id") or 0) == int(account_id)), None)
    if not me:
        return None
    stats = me.get("stats") or [{}]
    last = stats[-1] if stats else {}
    duration = int(info.get("duration_s") or last.get("time_stamp_s") or 0)
    winner = info.get("winning_team")
    team = int(me.get("team") or 0)
    win = winner is not None and team == int(winner)
    hero = hero_name(me.get("hero_id"))
    k = int(me.get("kills") or 0)
    d = int(me.get("deaths") or 0)
    a = int(me.get("assists") or 0)
    nw = int(me.get("net_worth") or last.get("net_worth") or 0)
    lh = int(me.get("last_hits") or 0)
    dn = int(me.get("denies") or 0)
    level = int(me.get("level") or last.get("level") or 0)
    dmg = int(last.get("player_damage") or 0)
    taken = int(last.get("player_damage_taken") or 0)
    mitig = int(last.get("damage_mitigated") or 0)
    heal = int(last.get("player_healing") or 0)
    deaths = me.get("death_details") or []
    early = sum(1 for x in deaths
                if float(x.get("game_time_s") or 0) < 840)
    first = min((float(x.get("game_time_s") or 0) for x in deaths),
                default=None)
    kda = (k + a) / max(1, d)

    mates = [p for p in players if int(p.get("team") or 0) == team]
    dmg_values = [int((p.get("stats") or [{}])[-1].get("player_damage") or 0)
                  for p in mates]
    nw_values = [int(p.get("net_worth") or 0) for p in mates]
    dmg_rank = 1 + sum(1 for v in dmg_values if v > dmg)
    nw_rank = 1 + sum(1 for v in nw_values if v > nw)
    team_nw = sum(int(p.get("net_worth") or 0) for p in mates)
    share = 100.0 * nw / team_nw if team_nw else 0.0
    obj_counts = {0: 0, 1: 0}
    for obj in (info.get("objectives") or []):
        if obj.get("destroyed_time_s") is not None:
            obj_counts[int(obj.get("team") or 0)] += 1
    obj0, obj1 = obj_counts[0], obj_counts[1]
    mid = (info.get("mid_boss") or [None])[0]

    emb = discord.Embed(
        title=f"{'Vitória' if win else 'Derrota'} · {hero}",
        description=(f"**{name}** · "
                     f"{mode_label(info.get('match_mode'), info.get('game_mode'))}"
                     f" · {duration // 60} min · lane "
                     f"{me.get('assigned_lane') or '?'}"),
        color=0x4CAF50 if win else 0xC0392B,
        timestamp=discord.utils.utcnow())
    emb.add_field(name="KDA", value=f"**{k}/{d}/{a}** · {kda:.2f}", inline=True)
    if duration:
        emb.add_field(name="Almas",
                      value=f"**{fmt_k(nw)}** · {nw / (duration / 60):.0f}/min",
                      inline=True)
    else:
        emb.add_field(name="Almas", value=f"**{fmt_k(nw)}**", inline=True)
    emb.add_field(name="Farm",
                  value=f"{lh} LH · {dn} denies · nível {level}", inline=True)
    emb.add_field(name="Dano",
                  value=(f"{fmt_k(dmg)} causado\n{fmt_k(taken)} recebido · "
                         f"{fmt_k(mitig)} mitigado"), inline=True)
    emb.add_field(name="Cura", value=fmt_k(heal), inline=True)
    emb.add_field(name="Time",
                  value=(f"{'Amber' if team == 0 else 'Sapphire'} · "
                         f"{share:.0f}% das almas do time"), inline=True)
    morte = f"{d} mortes"
    if early:
        morte += f" · {early} antes dos 14 min"
    if first is not None:
        morte += f" · 1ª em {fmt_dur(first)}"
    emb.add_field(name="Mortes", value=morte, inline=False)
    destaque = []
    if dmg_rank:
        destaque.append(f"{dmg_rank}º em dano do time")
    if nw_rank:
        destaque.append(f"{nw_rank}º em almas do time")
    if destaque:
        emb.add_field(name="Destaque", value=" · ".join(destaque), inline=False)
    mapa = []
    if obj0 or obj1:
        mapa.append(f"estruturas perdidas: Amber {obj0} × {obj1} Sapphire")
    if mid:
        quem = "Amber" if int(mid.get("team_killed") or 0) == 0 else "Sapphire"
        mapa.append(f"Mid Boss: {quem} aos "
                    f"{fmt_dur(mid.get('destroyed_time_s'))}")
    if mapa:
        emb.add_field(name="Mapa", value="\n".join(mapa), inline=False)
    emb.set_footer(text=f"Partida {match_id} · deadlock-api")
    return emb


class HistoryView(discord.ui.View):
    def __init__(self, *, account_id, name, matches, base_embed):
        super().__init__(timeout=300)
        self.account_id = int(account_id)
        self.name = name
        self.matches = matches
        self.base_embed = base_embed
        self._msg = None

        options = []
        for m in matches[:25]:
            win = match_win(m)
            when = time.strftime("%d/%m %H:%M",
                                 time.localtime(float(m.get("start_time") or 0)))
            hero = hero_name(m.get("hero_id"))
            dur = int((m.get("match_duration_s") or 0) // 60)
            label = f"{when} · {hero} · {'V' if win else 'D'}"
            desc = (f"{m.get('player_kills', 0)}/{m.get('player_deaths', 0)}/"
                    f"{m.get('player_assists', 0)} · {dur}min · "
                    f"{mode_label(m.get('match_mode'), m.get('game_mode'))}")
            options.append(discord.SelectOption(
                label=label[:100], description=desc[:100],
                value=str(m.get("match_id"))))
        if options:
            select = discord.ui.Select(
                placeholder="Escolha uma partida para analisar…",
                options=options, min_values=1, max_values=1)
            select.callback = self.on_pick
            self.add_item(select)
        back = discord.ui.Button(label="Voltar",
                                 style=discord.ButtonStyle.secondary, row=1)
        back.callback = self.on_back
        self.add_item(back)

    async def on_pick(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or []
        if not values:
            return
        mid = values[0]
        await interaction.response.defer()
        md = await asyncio.to_thread(match_metadata, mid)
        emb = (build_analysis_embed(md, mid, self.account_id, self.name)
               if md else None)
        if not emb:
            await interaction.edit_original_response(
                content="não consegui carregar a análise dessa partida")
            return
        await interaction.edit_original_response(
            content=None, embed=emb, view=self)

    async def on_back(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            content=None, embed=self.base_embed, view=self)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self._msg is not None:
            try:
                await self._msg.edit(view=self)
            except discord.HTTPException:
                pass


class Tracker:
    def __init__(self):
        global TRACKER
        TRACKER = self
        self.reg = load_reg()
        self.history = load_hist()
        self.games = {}
        self.panels = {}
        self.notices = {}
        self.sticky_tasks = {}
        self.last_repost = {}
        self.last_hist = {}

    def resolve(self, text):
        text = (text or "").strip()
        if not text:
            return {"error": "informe um SteamID, URL ou nome"}
        aid = to_account_id(text)
        if aid is None:
            results = search_players(text)
            if not results:
                return {"error": "não achei esse jogador no Steam"}
            exatos = [r for r in results
                      if (r.get("personaname") or "").lower() == text.lower()]
            if len(exatos) == 1:
                prof = exatos[0]
            elif len(results) == 1:
                prof = results[0]
            else:
                return {"candidates": results[:5]}
            aid = int(prof["account_id"])
        prof = profiles([aid]).get(aid)
        if not prof:
            return {"error": "conta Steam não encontrada"}
        return {"player": {
            "account_id": aid,
            "name": prof.get("personaname") or f"#{aid}",
            "avatar": prof.get("avatar"),
            "profileurl": prof.get("profileurl"),
            "matches": prof.get("matches_played_last_30d"),
        }}

    def find(self, gid, text):
        cfg = self.reg.get(str(gid)) or {}
        alvo = (text or "").strip().lower()
        for aid, p in cfg.get("players", {}).items():
            if alvo in (str(aid), (p.get("name") or "").lower(),
                        (p.get("profileurl") or "").lower()):
                return int(aid), p
        return None, None

    def channel_of(self, gid):
        return (self.reg.get(str(gid)) or {}).get("channel") or 0

    def is_channel(self, channel_id):
        return any((c or {}).get("channel") == channel_id for c in self.reg.values())

    def queue_ok(self, cfg, match):
        modes = cfg.get("modes") or []
        if not modes:
            return True
        return any(t in modes for t in
                   mode_tokens(match.get("match_mode"), match.get("game_mode")))

    async def ensure_channel(self, bot, guild):
        gid = str(guild.id)
        cfg = self.reg.setdefault(gid, {"channel": 0, "players": {}, "modes": []})
        ch = guild.get_channel(cfg.get("channel") or 0)
        if ch:
            return ch
        ch = discord.utils.get(guild.text_channels, name=CHANNEL_NAME)
        cat = None
        if not ch:
            cat = discord.utils.find(
                lambda c: "deadlock" in c.name.lower(), guild.categories)
            if cat is None:
                try:
                    cat = await guild.create_category(
                        "DEADLOCK", reason="canal de avisos do deadlock")
                except (discord.Forbidden, discord.HTTPException):
                    cat = None
            try:
                ch = await guild.create_text_channel(
                    CHANNEL_NAME, category=cat,
                    topic="Avisos de partida · /deadlock registrar",
                    reason="canal de avisos do deadlock")
            except (discord.Forbidden, discord.HTTPException) as e:
                print(f"sem permissao para criar canal em {guild.name}: {e}")
                return None
        cfg["channel"] = ch.id
        save_reg()
        if ch.category is None and cat:
            try:
                await ch.edit(category=cat)
            except discord.HTTPException:
                pass
        return ch

    def panel_rows(self, gid):
        cfg = self.reg.get(str(gid)) or {}
        players = list(cfg.get("players", {}).items())
        ids = [int(aid) for aid, _ in players]
        profs = profiles(ids)
        rks = ranks(ids)
        rows = []
        for aid_s, p in players:
            aid = int(aid_s)
            rk = rks.get(aid) or {}
            badge = int(rk.get("badge") or 0)
            name = p.get("name") or (profs.get(aid) or {}).get("personaname") or f"#{aid}"
            extra = ""
            match = self.games.get(aid)
            if match:
                me = next((x for x in match.get("players", [])
                           if int(x["account_id"]) == aid), None)
                extra = f" 🔴 {hero_name(me.get('hero_id')) if me else 'em partida'}"
            rows.append((badge, aid, name, extra))
        rows.sort(key=lambda x: -x[0])
        linhas = []
        for i, (badge, aid, name, extra) in enumerate(rows, 1):
            linhas.append(f"`{i:02d}` **{name}** · {rank_name(badge)}{extra}")
        now = time.time()
        atuais = {int(a) for a in cfg.get("players", {})}
        hist = [h for h in self.history
                if h.get("gid") == gid and h.get("account_id") in atuais
                and now - h.get("ended", 0) < 86400]
        hist.sort(key=lambda h: h.get("ended", 0), reverse=True)
        hl = []
        for h in hist[:8]:
            marca = "🟢" if h.get("win") else "🔴"
            hora = time.strftime("%H:%M", time.localtime(h.get("ended", 0)))
            delta = h.get("delta")
            dtxt = f" ({delta:+d})" if delta not in (None, 0) else ""
            hl.append(f"{marca} `{hora}` **{h.get('name')}** · {h.get('hero')} · "
                      f"{h.get('k')}/{h.get('d')}/{h.get('a')}{dtxt}")
        return linhas, hl, len(players)

    async def panel_embed(self, bot, gid):
        linhas, hl, n = await asyncio.to_thread(self.panel_rows, gid)
        cfg = self.reg.get(str(gid)) or {}
        emb = discord.Embed(
            timestamp=discord.utils.utcnow(),
            title="Jogadores vigiados · Deadlock",
            description="\n".join(linhas) or
                        "Ninguém cadastrado.\nUse `/deadlock registrar`.",
            color=ACCENT)
        if hl:
            emb.add_field(name="Últimas 24 h", value="\n".join(hl), inline=False)
        modes = cfg.get("modes") or []
        m_txt = ", ".join(MODE_NAMES.get(m, m) for m in modes) if modes else "todas"
        emb.set_footer(text=f"{n} jogador(es) · filas: {m_txt}"
                            f" · /deadlock registrar · /deadlock filas")
        return emb

    async def update_panel(self, bot, gid, force=False):
        gid = str(gid)
        cfg = self.reg.get(gid)
        if not cfg:
            return
        ch = bot.get_channel(cfg.get("channel") or 0)
        if not ch:
            return
        msg = self.panels.get(gid)
        now = time.monotonic()
        if not force and msg and now - self.last_repost.get(gid, 0) < 20:
            return
        emb = await self.panel_embed(bot, gid)
        if msg:
            try:
                await msg.edit(embed=emb, attachments=[])
                self.last_repost[gid] = now
                return
            except discord.HTTPException as e:
                print("dl painel:", e)
        new = await ch.send(embed=emb)
        self.panels[gid] = new
        self.last_repost[gid] = now
        if msg:
            try:
                await msg.delete()
            except discord.HTTPException:
                pass

    async def recover_panel(self, bot, gid, ch):
        try:
            async for m in ch.history(limit=50):
                if m.author.id != bot.user.id:
                    continue
                e = m.embeds[0] if m.embeds else None
                title = (e.title or "") if e else ""
                if title == "Jogadores vigiados · Deadlock":
                    if not self.panels.get(str(gid)):
                        self.panels[str(gid)] = m
                elif "entrou em partida" in (m.content or "") and m.attachments:
                    try:
                        await m.delete()
                    except discord.HTTPException:
                        pass
        except discord.HTTPException:
            pass

    async def move_panel(self, bot, gid):
        gid = str(gid)
        cfg = self.reg.get(gid)
        if not cfg:
            return
        ch = bot.get_channel(cfg.get("channel") or 0)
        if not ch:
            return
        old = self.panels.get(gid)
        emb = await self.panel_embed(bot, gid)
        new = await ch.send(embed=emb)
        self.panels[gid] = new
        self.last_repost[gid] = time.monotonic()
        if old:
            try:
                await old.delete()
            except discord.HTTPException:
                pass

    def schedule_sticky(self, bot, gid):
        gid = str(gid)
        task = self.sticky_tasks.get(gid)
        if task and not task.done():
            return

        async def run():
            try:
                await asyncio.sleep(6)
                await self.move_panel(bot, gid)
            except Exception as e:
                print("dl sticky:", e)
            finally:
                self.sticky_tasks.pop(gid, None)

        self.sticky_tasks[gid] = asyncio.create_task(run())

    async def send_notice(self, bot, gid, entries, match, edit=None):
        cfg = self.reg.get(str(gid))
        ch = bot.get_channel(cfg.get("channel") or 0) if cfg else None
        if not ch:
            return
        text, buf = await asyncio.to_thread(compose_notice, match, entries)
        focus = {aid for aid, _, _ in entries}
        try:
            att = [discord.File(buf, "faixa.png")]
            if edit is not None:
                await edit.edit(content=text, embed=None, attachments=att)
                msg = edit
            else:
                msg = await ch.send(content=text, files=att)
            self.notices.setdefault(str(gid), {})[str(match["match_id"])] = {
                "msg": msg, "players": focus, "match": match,
                "updated": time.time(),
            }
        except discord.HTTPException as e:
            print("dl aviso:", e)

    async def drop_notice(self, bot, gid, mid):
        entry = self.notices.get(str(gid), {}).pop(str(mid), None)
        if entry and entry.get("msg"):
            try:
                await entry["msg"].delete()
            except discord.HTTPException:
                pass

    async def sync_notices(self, bot, gid):
        gid = str(gid)
        cfg = self.reg.get(gid) or {}
        live = {}
        for aid_s, p in cfg.get("players", {}).items():
            aid = int(aid_s)
            match = self.games.get(aid)
            if match and self.queue_ok(cfg, match):
                live.setdefault(str(match["match_id"]), []).append((aid, p, match))
        cur = self.notices.setdefault(gid, {})
        now = time.time()
        for mid, entries in live.items():
            entry = cur.get(mid)
            focus = {aid for aid, _, _ in entries}
            if (entry and entry.get("players") == focus
                    and now - entry.get("updated", 0) < LIVE_REFRESH):
                continue
            await self.send_notice(bot, gid, entries, entries[0][2],
                                   edit=(entry or {}).get("msg"))
        for mid, entry in list(cur.items()):
            match = entry.get("match") or {}
            still = any(self.games.get(aid) and
                        str(self.games[aid].get("match_id")) == mid
                        for aid in entry.get("players", set()))
            if mid not in live and still:
                await self.drop_notice(bot, gid, mid)
            elif now - float(match.get("start_time") or now) > 3 * 3600:
                await self.drop_notice(bot, gid, mid)

    async def check_history(self, bot):
        accounts = {}
        for gid, cfg in list(self.reg.items()):
            for aid_s, p in list(cfg.get("players", {}).items()):
                try:
                    aid = int(aid_s)
                except ValueError:
                    continue
                accounts.setdefault(aid, []).append((gid, p))
        now = time.time()
        touched = set()
        for aid, entries in accounts.items():
            if now - self.last_hist.get(aid, 0) < HIST_INTERVAL:
                continue
            self.last_hist[aid] = now
            try:
                hist = await asyncio.to_thread(match_history, aid)
            except Exception as e:
                print("dl historico:", e)
                continue
            if not hist:
                continue
            newest = hist[0]
            mid = newest.get("match_id")
            for gid, p in entries:
                cfg = self.reg.get(gid)
                if not cfg:
                    continue
                if not p.get("last_match"):
                    p["last_match"] = mid
                    save_reg()
                    continue
                if mid == p.get("last_match"):
                    continue
                p["last_match"] = mid
                save_reg()
                if not self.queue_ok(cfg, newest):
                    continue
                self.history.append({
                    "gid": gid,
                    "account_id": aid,
                    "match_id": mid,
                    "name": p.get("name") or f"#{aid}",
                    "hero": hero_name(newest.get("hero_id")),
                    "win": match_win(newest),
                    "k": newest.get("player_kills", 0),
                    "d": newest.get("player_deaths", 0),
                    "a": newest.get("player_assists", 0),
                    "duration": int((newest.get("match_duration_s") or 0) // 60),
                    "mode": mode_label(newest.get("match_mode"),
                                       newest.get("game_mode")),
                    "delta": newest.get("ranked_delta"),
                    "ended": time.time(),
                })
                touched.add(gid)
                if (self.games.get(aid)
                        and str(self.games[aid].get("match_id")) == str(mid)):
                    self.games[aid] = None
                await self.drop_notice(bot, gid, mid)
        if touched:
            save_hist()
            for gid in touched:
                await self.update_panel(bot, gid, force=True)

    async def check_all(self, bot):
        accounts = {}
        for gid, cfg in list(self.reg.items()):
            for aid_s, p in list(cfg.get("players", {}).items()):
                try:
                    aid = int(aid_s)
                except ValueError:
                    continue
                accounts.setdefault(aid, []).append((gid, p))
        if not accounts:
            return
        try:
            active = await asyncio.to_thread(active_matches, list(accounts))
        except Exception as e:
            print("dl ativas:", e)
            active = []
        match_of = {}
        for match in active:
            for pl in match.get("players", []):
                aid = int(pl.get("account_id") or 0)
                if aid in accounts:
                    match_of[aid] = match
        changed = set()
        for aid, entries in accounts.items():
            old = self.games.get(aid)
            new = match_of.get(aid)
            if (old or {}).get("match_id") != (new or {}).get("match_id"):
                for gid, _ in entries:
                    changed.add(gid)
            self.games[aid] = new
        for gid, cfg in list(self.reg.items()):
            if cfg.get("channel"):
                try:
                    await self.sync_notices(bot, gid)
                except Exception as e:
                    print("dl sync:", e)
        try:
            await self.check_history(bot)
        except Exception as e:
            print("dl check_history:", e)
        for gid in changed:
            try:
                await self.update_panel(bot, gid, force=True)
            except Exception as e:
                print("dl painel:", e)


TRACKER = None


def add_commands(bot, tracker):
    group = app_commands.Group(
        name="deadlock", description="Partidas e jogadores de Deadlock")

    @group.command(name="canal", description="Cria ou define o canal de avisos do Deadlock")
    @app_commands.describe(canal="Canal de texto (vazio = cria #partidas-deadlock)")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def canal(inter: discord.Interaction, canal: discord.TextChannel = None):
        if not inter.guild:
            await inter.response.send_message("use em um servidor", ephemeral=True)
            return
        gid = str(inter.guild_id)
        cfg = tracker.reg.setdefault(gid, {"channel": 0, "players": {}, "modes": []})
        if canal is None:
            canal = await tracker.ensure_channel(bot, inter.guild)
            if not canal:
                await inter.response.send_message(
                    "não tenho permissão de **Gerenciar Canais** para criar "
                    "#partidas-deadlock.\nReautorize o bot ou use "
                    "`/deadlock canal #algum-canal`.",
                    ephemeral=True)
                return
        cfg["channel"] = canal.id
        save_reg()
        await tracker.update_panel(bot, gid, force=True)
        await inter.response.send_message(
            f"avisos do Deadlock vão para {canal.mention}", ephemeral=True)

    @group.command(name="registrar", description="Adiciona um jogador do Deadlock")
    @app_commands.describe(jogador="SteamID64, ID 32 bits, URL do perfil ou nome Steam")
    async def registrar(inter: discord.Interaction, jogador: str):
        if not inter.guild:
            await inter.response.send_message("use em um servidor", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        res = await asyncio.to_thread(tracker.resolve, jogador)
        if res.get("error"):
            await inter.followup.send(res["error"], ephemeral=True)
            return
        if res.get("candidates"):
            linhas = []
            for c in res["candidates"]:
                linhas.append(f"`{c['account_id']}` · {c.get('personaname')} · "
                              f"{c.get('matches_played_last_30d', 0)} partidas/30d")
            await inter.followup.send(
                "achei vários; repita com o ID:\n" + "\n".join(linhas),
                ephemeral=True)
            return
        p = res["player"]
        aid = int(p["account_id"])
        gid = str(inter.guild_id)
        cfg = tracker.reg.setdefault(gid, {"channel": 0, "players": {}, "modes": []})
        hist = await asyncio.to_thread(match_history, aid)
        last = hist[0].get("match_id") if hist else 0
        cfg["players"][str(aid)] = {
            "name": p["name"],
            "account_id": aid,
            "avatar": p.get("avatar"),
            "profileurl": p.get("profileurl"),
            "last_match": last,
            "added_by": inter.user.id,
        }
        save_reg()
        ch = await tracker.ensure_channel(bot, inter.guild)
        await tracker.update_panel(bot, gid, force=True)
        await tracker.check_all(bot)
        estado = "em partida agora" if tracker.games.get(aid) else "fora de partida"
        extra = ""
        if not p.get("matches"):
            extra = " · sem partidas nos últimos 30 dias"
        await inter.followup.send(
            f"vigiando **{p['name']}** (ID {aid}) · {estado}{extra}",
            ephemeral=True)

    @group.command(name="remover", description="Para de vigiar um jogador do Deadlock")
    @app_commands.describe(jogador="Nome ou ID cadastrado")
    async def remover(inter: discord.Interaction, jogador: str):
        if not inter.guild:
            await inter.response.send_message("use em um servidor", ephemeral=True)
            return
        gid = str(inter.guild_id)
        cfg = tracker.reg.get(gid) or {}
        aid, p = tracker.find(gid, jogador)
        if aid is None:
            await inter.response.send_message("não achei esse jogador na lista",
                                              ephemeral=True)
            return
        cfg.get("players", {}).pop(str(aid), None)
        tracker.games.pop(aid, None)
        save_reg()
        for mid, entry in list(tracker.notices.get(gid, {}).items()):
            if aid in entry.get("players", set()):
                entry["players"].discard(aid)
                if not entry["players"]:
                    await tracker.drop_notice(bot, gid, mid)
        await tracker.update_panel(bot, gid, force=True)
        await inter.response.send_message(f"removido: {p.get('name')}",
                                          ephemeral=True)

    @group.command(name="lista", description="Mostra os jogadores do Deadlock vigiados")
    async def lista(inter: discord.Interaction):
        gid = str(inter.guild_id)
        await inter.response.defer(ephemeral=True)
        linhas, _, n = await asyncio.to_thread(tracker.panel_rows, gid)
        if not n:
            await inter.followup.send("ninguém cadastrado ainda", ephemeral=True)
            return
        await inter.followup.send("\n".join(linhas), ephemeral=True)

    @group.command(name="historico",
                   description="Histórico de partidas e análise detalhada")
    @app_commands.describe(jogador="Jogador vigiado (opcional se só houver um)")
    async def historico(inter: discord.Interaction, jogador: str = None):
        if not inter.guild:
            await inter.response.send_message("use em um servidor", ephemeral=True)
            return
        gid = str(inter.guild_id)
        cfg = tracker.reg.get(gid) or {}
        players = cfg.get("players", {})
        if not players:
            await inter.response.send_message(
                "ninguém cadastrado; use `/deadlock registrar`", ephemeral=True)
            return
        if jogador:
            aid, p = tracker.find(gid, jogador)
            if aid is None:
                await inter.response.send_message(
                    "não achei esse jogador na lista", ephemeral=True)
                return
        elif len(players) == 1:
            aid_s, p = next(iter(players.items()))
            aid = int(aid_s)
        else:
            nomes = ", ".join(p.get("name") or a for a, p in players.items())
            await inter.response.send_message(
                f"especifique o jogador: {nomes}", ephemeral=True)
            return
        await inter.response.defer(ephemeral=True)
        hist = await asyncio.to_thread(match_history, aid)
        if not hist:
            await inter.followup.send("sem partidas recentes", ephemeral=True)
            return
        recent = hist[:12]
        name = p.get("name") or f"#{aid}"
        emb = build_history_embed(name, recent)
        view = HistoryView(account_id=aid, name=name, matches=recent,
                           base_embed=emb)
        view._msg = await inter.followup.send(embed=emb, view=view,
                                              ephemeral=True)

    @group.command(name="filas", description="Quais modos geram aviso (padrao: todos)")
    @app_commands.describe(filas="todas, rankeada, normal, street")
    async def filas(inter: discord.Interaction, filas: str = "todas"):
        gid = str(inter.guild_id)
        cfg = tracker.reg.setdefault(gid, {"channel": 0, "players": {}, "modes": []})
        txt = (filas or "").strip().lower()
        txt = txt.replace("street brawl", "street").replace("brawl", "street")
        txt = txt.replace("ranqueada", "ranked").replace("rankeada", "ranked")
        tokens = [x for x in re.split(r"[,\s]+", txt) if x]
        allowed = {"ranked", "normal", "street"}
        if not tokens or "todas" in tokens or "all" in tokens:
            cfg["modes"] = []
        else:
            invalidos = [x for x in tokens if x not in allowed]
            if invalidos:
                await inter.response.send_message(
                    "use `todas`, `rankeada`, `normal` ou `street`",
                    ephemeral=True)
                return
            cfg["modes"] = tokens
        save_reg()
        await tracker.sync_notices(bot, gid)
        await tracker.update_panel(bot, gid, force=True)
        atual = ", ".join(MODE_NAMES.get(m, m) for m in cfg["modes"]) or "todas"
        await inter.response.send_message(f"modos com aviso: {atual}",
                                          ephemeral=True)

    @group.command(name="painel", description="Reposta o painel do Deadlock no fim do canal")
    async def painel(inter: discord.Interaction):
        await inter.response.defer(ephemeral=True)
        await tracker.update_panel(bot, str(inter.guild_id), force=True)
        await inter.followup.send("painel atualizado", ephemeral=True)

    @group.command(name="verificar", description="Força uma checagem agora")
    async def verificar(inter: discord.Interaction):
        await inter.response.defer(ephemeral=True)
        await tracker.check_all(bot)
        await inter.followup.send("checagem feita", ephemeral=True)

    bot.tree.add_command(group)
