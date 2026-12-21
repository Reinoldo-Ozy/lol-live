import asyncio
import json
import time
from pathlib import Path

import discord
import requests
from discord import app_commands

ROLE_NAMES = {
    "TOP": "topo", "JUNGLE": "jungla", "MIDDLE": "meio",
    "BOTTOM": "atirador", "UTILITY": "suporte",
}
SUMMONERS = {1: "Cleanse", 3: "Exhaust", 4: "Flash", 6: "Ghost", 7: "Heal",
             11: "Smite", 12: "Teleport", 14: "Ignite", 21: "Barrier"}


def fmt_k(n):
    n = float(n or 0)
    if abs(n) >= 1000:
        return f"{n / 1000:.1f}k"
    return f"{int(n)}"


def fmt_dur(secs):
    secs = max(0, int(secs or 0))
    return f"{secs // 60}:{secs % 60:02d}"


class LolHistory:
    def __init__(self, *, riot_get, champion_name, platforms, queues,
                 data_dir, reg, accent, game_modes=None):
        self.get = riot_get
        self.champion = champion_name
        self.platforms = platforms
        self.queues = queues
        self.game_modes = game_modes or {}
        self.data = Path(data_dir)
        self.reg = reg
        self.accent = accent
        self.cache = self.data / "lol_matches"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._items = None
        self._ver = None

    # ---------- cache / Riot ----------
    def _path(self, mid, kind=""):
        return self.cache / (f"{mid}.{kind}.json" if kind else f"{mid}.json")

    def _read(self, mid, kind=""):
        p = self._path(mid, kind)
        if p.exists():
            try:
                return json.loads(p.read_text())
            except Exception:
                return None
        return None

    def _write(self, mid, obj, kind=""):
        try:
            self._path(mid, kind).write_text(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    def match_ids(self, puuid, regional, count=10):
        return self.get(
            f"https://{regional}.api.riotgames.com/lol/match/v5/matches/"
            f"by-puuid/{puuid}/ids?start=0&count={int(count)}") or []

    def match(self, mid, regional):
        m = self._read(mid)
        if m:
            return m
        m = self.get(
            f"https://{regional}.api.riotgames.com/lol/match/v5/matches/{mid}")
        if m:
            self._write(mid, m)
        return m

    def timeline(self, mid, regional):
        t = self._read(mid, "timeline")
        if t:
            return t
        t = self.get(
            f"https://{regional}.api.riotgames.com/lol/match/v5/matches/"
            f"{mid}/timeline")
        if t:
            self._write(mid, t, "timeline")
        return t

    # ---------- Data Dragon ----------
    def _version(self):
        if self._ver:
            return self._ver
        f = self.cache / "ddragon_version.txt"
        if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400:
            try:
                self._ver = f.read_text().strip()
            except Exception:
                self._ver = ""
        if not self._ver:
            try:
                self._ver = requests.get(
                    "https://ddragon.leagueoflegends.com/api/versions.json",
                    timeout=15).json()[0]
                f.write_text(self._ver)
            except Exception:
                self._ver = ""
        return self._ver

    def _load_items(self):
        if self._items is not None:
            return self._items
        f = self.cache / "ddragon_items.json"
        data = None
        if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400:
            try:
                data = json.loads(f.read_text())
            except Exception:
                data = None
        if data is None:
            data = {}
            ver = self._version()
            if ver:
                try:
                    raw = requests.get(
                        f"https://ddragon.leagueoflegends.com/cdn/{ver}/"
                        "data/pt_BR/item.json", timeout=30).json()["data"]
                    data = {k: v["name"] for k, v in raw.items()}
                    f.write_text(json.dumps(data, ensure_ascii=False))
                except Exception:
                    data = {}
        self._items = data
        return data

    def item_name(self, iid):
        if not iid:
            return None
        return self._load_items().get(str(iid))

    # ---------- helpers ----------
    @staticmethod
    def me_of(match, puuid):
        for p in ((match or {}).get("info") or {}).get("participants", []):
            if p.get("puuid") == puuid:
                return p
        return None

    def when(self, info):
        ts = (info.get("gameCreation") or info.get("gameStartTimestamp") or 0) / 1000
        return time.strftime("%d/%m %H:%M", time.localtime(ts))

    def queue(self, info):
        q = info.get("queueId")
        if q in self.queues:
            return self.queues[q]
        gm = str(info.get("gameMode") or "").upper()
        return self.game_modes.get(gm, info.get("gameMode") or "?")

    def resolve(self, gid, text):
        players = (self.reg.get(str(gid)) or {}).get("players", {})
        if not text:
            if len(players) == 1:
                pu, p = next(iter(players.items()))
                return pu, p
            return None, None
        alvo = text.strip().lower()
        for pu, p in players.items():
            riot = (p.get("riot") or "").lower()
            if alvo in (riot, riot.split("#")[0], str(pu).lower()):
                return pu, p
        return None, None

    # ---------- embeds ----------
    def build_history(self, name, matches, puuid):
        linhas = []
        for i, m in enumerate(matches, 1):
            me = self.me_of(m, puuid)
            if not me:
                continue
            info = m.get("info") or {}
            cs = (int(me.get("totalMinionsKilled") or 0)
                  + int(me.get("neutralMinionsKilled") or 0))
            linhas.append(
                f"`{i:02d}` {'🟢' if me.get('win') else '🔴'} "
                f"`{self.when(info)}` **{self.champion(me.get('championId'))}** · "
                f"{me.get('kills', 0)}/{me.get('deaths', 0)}/"
                f"{me.get('assists', 0)} · {cs} CS · "
                f"{int((info.get('gameDuration') or 0) // 60)}min · "
                f"{self.queue(info)}")
        emb = discord.Embed(
            title=f"Histórico · {name}",
            description="\n".join(linhas) or "Sem partidas recentes.",
            color=self.accent,
            timestamp=discord.utils.utcnow())
        emb.set_footer(text="Escolha uma partida no menu para ver a análise completa.")
        return emb

    def build_options(self, matches, puuid):
        opts = []
        for m in matches[:25]:
            me = self.me_of(m, puuid)
            if not me:
                continue
            info = m.get("info") or {}
            mins = int((info.get("gameDuration") or 0) // 60)
            label = (f"{self.when(info)} · {self.champion(me.get('championId'))} · "
                     f"{'V' if me.get('win') else 'D'}")
            desc = (f"{me.get('kills', 0)}/{me.get('deaths', 0)}/"
                    f"{me.get('assists', 0)} · {mins}min · {self.queue(info)}")
            opts.append(discord.SelectOption(
                label=label[:100], description=desc[:100],
                value=m["metadata"]["matchId"]))
        return opts

    def build(self, name, matches, puuid):
        return self.build_history(name, matches, puuid), self.build_options(matches, puuid)

    def analysis_embed(self, match, puuid, name, timeline=None):
        me = self.me_of(match, puuid)
        if not me:
            return None
        info = match.get("info") or {}
        dur = int(info.get("gameDuration") or 0)
        mins = max(1.0, dur / 60)
        win = bool(me.get("win"))
        k = int(me.get("kills") or 0)
        d = int(me.get("deaths") or 0)
        a = int(me.get("assists") or 0)
        cs = (int(me.get("totalMinionsKilled") or 0)
              + int(me.get("neutralMinionsKilled") or 0))
        gold = int(me.get("goldEarned") or 0)
        dmg = int(me.get("totalDamageDealtToChampions") or 0)
        taken = int(me.get("totalDamageTaken") or 0)
        mitig = int(me.get("damageSelfMitigated") or 0)
        heal = int(me.get("totalHeal") or 0)
        vision = int(me.get("visionScore") or 0)
        wards = int(me.get("wardsPlaced") or 0)
        control = int(me.get("visionWardsBoughtInGame") or 0)
        team = me.get("teamId")
        mates = [p for p in info.get("participants", [])
                 if p.get("teamId") == team]
        team_kills = sum(int(p.get("kills") or 0) for p in mates) or 1
        kp = 100.0 * (k + a) / team_kills
        dmg_rank = 1 + sum(1 for p in mates
                           if int(p.get("totalDamageDealtToChampions") or 0) > dmg)
        gold_rank = 1 + sum(1 for p in mates
                            if int(p.get("goldEarned") or 0) > gold)
        vis_rank = 1 + sum(1 for p in mates
                           if int(p.get("visionScore") or 0) > vision)
        kda = (k + a) / max(1, d)

        my_team = next((t for t in info.get("teams", [])
                        if t.get("teamId") == team), {})
        enemy_team = next((t for t in info.get("teams", [])
                           if t.get("teamId") != team), {})

        def obj(t, key):
            return int((t.get(key) or {}).get("kills") or 0)

        mo = my_team.get("objectives") or {}
        eo = enemy_team.get("objectives") or {}
        items = [self.item_name(me.get(f"item{i}")) for i in range(7)]
        items = [x for x in items if x]
        spells = [SUMMONERS.get(me.get("summoner1Id")),
                  SUMMONERS.get(me.get("summoner2Id"))]
        spells = [x for x in spells if x]
        role = ROLE_NAMES.get(me.get("teamPosition") or "",
                              me.get("teamPosition") or "?")

        emb = discord.Embed(
            title=f"{'Vitória' if win else 'Derrota'} · "
                  f"{self.champion(me.get('championId'))}",
            description=(f"**{name}** · {self.queue(info)} · {dur // 60} min · "
                         f"{role}" + (f" · {' + '.join(spells)}" if spells else "")),
            color=0x4CAF50 if win else 0xC0392B,
            timestamp=discord.utils.utcnow())
        ver = self._version()
        champ_key = me.get("championName")
        if ver and champ_key:
            emb.set_thumbnail(
                url=f"https://ddragon.leagueoflegends.com/cdn/{ver}/"
                    f"img/champion/{champ_key}.png")

        emb.add_field(name="KDA", value=f"**{k}/{d}/{a}** · {kda:.2f}", inline=True)
        emb.add_field(name="CS", value=f"**{cs}** · {cs / mins:.1f}/min", inline=True)
        emb.add_field(name="Ouro",
                      value=f"**{fmt_k(gold)}** · {gold / mins:.0f}/min", inline=True)
        emb.add_field(name="Dano",
                      value=(f"{fmt_k(dmg)} causado\n{fmt_k(taken)} recebido · "
                             f"{fmt_k(mitig)} mitigado"), inline=True)
        emb.add_field(name="Visão",
                      value=f"{vision} · {wards} wards · {control} control",
                      inline=True)
        if heal:
            emb.add_field(name="Cura", value=fmt_k(heal), inline=True)
        emb.add_field(name="Participação",
                      value=(f"{kp:.0f}% das kills · {dmg_rank}º dano · "
                             f"{gold_rank}º ouro · {vis_rank}º visão"),
                      inline=False)
        if items:
            emb.add_field(name="Itens", value=" · ".join(items), inline=False)
        emb.add_field(
            name="Objetivos",
            value=(f"torres {obj(mo, 'tower')}x{obj(eo, 'tower')} · "
                   f"dragões {obj(mo, 'dragon')}x{obj(eo, 'dragon')} · "
                   f"barons {obj(mo, 'baron')}x{obj(eo, 'baron')} · "
                   f"arautos {obj(mo, 'riftHerald')}x{obj(eo, 'riftHerald')}"),
            inline=False)
        if timeline:
            tl = self.timeline_stats(match, timeline, me)
            if tl:
                emb.add_field(name="Timeline", value=tl, inline=False)
        mid = (match.get("metadata") or {}).get("matchId")
        emb.set_footer(text=f"Partida {mid} · Riot match-v5")
        return emb

    def timeline_stats(self, match, timeline, me):
        frames = (timeline or {}).get("info", {}).get("frames", [])
        if not frames:
            return None
        evs = [e for f in frames for e in f.get("events", [])]
        pid = me.get("participantId")
        deaths = [e for e in evs
                  if e.get("type") == "CHAMPION_KILL"
                  and e.get("victimId") == pid]
        early = sum(1 for e in deaths if int(e.get("timestamp") or 0) < 840000)
        solo = sum(1 for e in deaths if not e.get("assistingParticipantIds"))
        first = min((int(e.get("timestamp") or 0) for e in deaths), default=None)
        info = match.get("info") or {}
        role = me.get("teamPosition") or ""
        opp = next((p for p in info.get("participants", [])
                    if p.get("teamId") != me.get("teamId")
                    and role and p.get("teamPosition") == role), None)
        f14 = min(frames, key=lambda f: abs(int(f.get("timestamp") or 0) - 840000))
        frames14 = f14.get("participantFrames") or {}
        pf = frames14.get(str(pid), {})
        of = (frames14.get(str(opp.get("participantId")), {}) if opp else {})
        gd = int(pf.get("currentGold") or 0) - int(of.get("currentGold") or 0)
        csd = (int(pf.get("minionsKilled") or 0)
               + int(pf.get("jungleMinionsKilled") or 0)
               - int(of.get("minionsKilled") or 0)
               - int(of.get("jungleMinionsKilled") or 0))
        xpd = int(pf.get("xp") or 0) - int(of.get("xp") or 0)
        linhas = []
        if deaths:
            linha = f"{len(deaths)} mortes · {early} antes dos 14 min"
            if solo:
                linha += f" · {solo} solo"
            if first is not None:
                linha += f" · 1ª em {fmt_dur(first // 1000)}"
            linhas.append(linha)
        if opp:
            linhas.append(
                f"aos 14 min vs {self.champion(opp.get('championId'))}: "
                f"{gd:+d} ouro · {csd:+d} CS · {xpd:+d} XP")
        return "\n".join(linhas) if linhas else None

    # ---------- commands ----------
    def add_commands(self, bot):
        group = app_commands.Group(
            name="lol", description="Histórico e análise de partidas do LoL")

        @group.command(name="historico",
                       description="Histórico de partidas e análise detalhada")
        @app_commands.describe(jogador="Nick#TAG vigiado (opcional se só houver um)")
        async def historico(inter: discord.Interaction, jogador: str = None):
            if not inter.guild:
                await inter.response.send_message("use em um servidor",
                                                  ephemeral=True)
                return
            gid = str(inter.guild_id)
            players = (self.reg.get(gid) or {}).get("players", {})
            if not players:
                await inter.response.send_message(
                    "ninguém cadastrado; use `/registrar Nick#TAG`",
                    ephemeral=True)
                return
            puuid, p = self.resolve(gid, jogador)
            if not puuid:
                if jogador:
                    await inter.response.send_message(
                        "não achei esse nick na lista", ephemeral=True)
                else:
                    nomes = ", ".join(x.get("riot") or k
                                      for k, x in players.items())
                    await inter.response.send_message(
                        f"especifique o jogador: {nomes}", ephemeral=True)
                return
            platform = (p.get("platform") or "br1").lower()
            regional = self.platforms.get(platform, "americas")
            await inter.response.defer(ephemeral=True)
            try:
                ids = await asyncio.to_thread(self.match_ids, puuid, regional, 10)
                matches = []
                for mid in ids:
                    m = await asyncio.to_thread(self.match, mid, regional)
                    if m and self.me_of(m, puuid):
                        matches.append(m)
            except RuntimeError as e:
                await inter.followup.send(f"erro: {e}", ephemeral=True)
                return
            except Exception as e:
                await inter.followup.send(f"erro ao buscar histórico: {e}",
                                          ephemeral=True)
                return
            if not matches:
                await inter.followup.send("sem partidas recentes", ephemeral=True)
                return
            name = p.get("riot") or puuid
            try:
                emb, options = await asyncio.to_thread(
                    self.build, name, matches, puuid)
            except Exception as e:
                await inter.followup.send(f"erro ao montar histórico: {e}",
                                          ephemeral=True)
                return
            view = HistoryView(self, puuid=puuid, regional=regional,
                               name=name, matches=matches,
                               options=options, base_embed=emb)
            view._msg = await inter.followup.send(embed=emb, view=view,
                                                  ephemeral=True)

        bot.tree.add_command(group)


class HistoryView(discord.ui.View):
    def __init__(self, hist, *, puuid, regional, name, matches, options,
                 base_embed):
        super().__init__(timeout=300)
        self.hist = hist
        self.puuid = puuid
        self.regional = regional
        self.name = name
        self.matches = matches
        self.base_embed = base_embed
        self._msg = None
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
        match = next((m for m in self.matches
                      if (m.get("metadata") or {}).get("matchId") == mid), None)
        try:
            if match is None:
                match = await asyncio.to_thread(self.hist.match, mid,
                                                self.regional)
            tl = await asyncio.to_thread(self.hist.timeline, mid, self.regional)
        except Exception:
            tl = None
        emb = None
        if match:
            emb = await asyncio.to_thread(self.hist.analysis_embed,
                                          match, self.puuid, self.name, tl)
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
