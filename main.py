"""
Bot de Discord - Loja de Chests (arquivo unico)

- Painel com botoes (Ver loja / Saldo / Comprar / Inventario)
- Compra por codigo de 4 letras/numeros
- Comandos apenas para quem tem "Gerenciar Servidor" ou superior
- Dados salvos em data.json (mesma pasta)

Requisitos: pip install -U "discord.py>=2.4"
Ative "Server Members Intent" no Developer Portal (aba Bot).
"""

import asyncio
import json
import os
import random
import string
import tempfile
from pathlib import Path

import discord
from discord import app_commands

# ============================================================
# CONFIG  (de preferencia use variaveis de ambiente no host)
# ============================================================
TOKEN = os.getenv("DISCORD_TOKEN") or "MTU3Njk3NzYzODMyNzU4NjgyNg.GQO4Zd.waTc4AngSnp9q5d_WXkTCWR1ZVpSu5jyuN-bBU"
GUILD_ID = os.getenv("GUILD_ID") or ""  # opcional: comandos aparecem na hora nesse servidor

COIN = "🪙"
YELLOW = 0xFFD500  # panel / shop color
MAX_COINS = 1_000_000_000
CODE_CHARS = string.ascii_uppercase + string.digits
DB_PATH = Path(__file__).resolve().parent / "data.json"

# ============================================================
# BANCO DE DADOS (JSON, escrita atomica)
# ============================================================
db: dict = {"guilds": {}}
purchase_lock = asyncio.Lock()


def load_db() -> None:
    global db
    if DB_PATH.exists():
        try:
            db = json.loads(DB_PATH.read_text(encoding="utf-8"))
            db.setdefault("guilds", {})
        except Exception as e:  # arquivo corrompido: nao sobrescreve, para o bot
            raise SystemExit(f"Erro ao ler {DB_PATH}: {e}")


def save_db() -> None:
    fd, tmp = tempfile.mkstemp(dir=str(DB_PATH.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DB_PATH)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def gdata(guild_id: int) -> dict:
    g = db["guilds"].setdefault(
        str(guild_id), {"balances": {}, "items": {}, "inventory": {}, "settings": {}}
    )
    for k in ("balances", "items", "inventory", "settings"):
        g.setdefault(k, {})
    return g


# ============================================================
# UTILIDADES
# ============================================================
def fmt(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def norm_code(raw: str) -> str:
    return (raw or "").strip().upper()


def valid_code(code: str) -> bool:
    return len(code) == 4 and all(c in CODE_CHARS for c in code)


def gen_code(items: dict) -> str | None:
    for _ in range(10_000):
        code = "".join(random.choices(CODE_CHARS, k=4))
        if code not in items:
            return code
    return None


def err(msg: str) -> discord.Embed:
    return discord.Embed(color=0xED4245, description=f"❌ {msg}")


def ok(msg: str) -> discord.Embed:
    return discord.Embed(color=0x57F287, description=f"✅ {msg}")


def is_staff(member) -> bool:
    return isinstance(member, discord.Member) and member.guild_permissions.manage_guild


def item_line(item: dict) -> str:
    if item["stock"] is None:
        stock = ""
    elif item["stock"] <= 0:
        stock = " · sold out"
    else:
        stock = f" · {item['stock']} left"
    desc = f"\n{item['description']}" if item.get("description") else ""
    role = f"\nComes with <@&{item['role_id']}>" if item.get("role_id") else ""
    return f"**{item['name']}** · `{item['code']}` · {fmt(item['price'])} coins{stock}{desc}{role}"


def shop_embed(data: dict) -> discord.Embed:
    items = sorted(data["items"].values(), key=lambda i: i["price"])
    emb = discord.Embed(color=YELLOW, title="Shop")
    if not items:
        emb.description = "Nothing for sale right now. Check back later."
        return emb
    text = "\n\n".join(item_line(i) for i in items)
    if len(text) > 3900:
        text = text[:3900] + "\n\n…"
    emb.description = text
    emb.set_footer(text="Hit Buy on the panel and enter an item's code to purchase it.")
    return emb


# ============================================================
# COMPRA
# ============================================================
async def do_purchase(interaction: discord.Interaction, raw_code: str) -> None:
    guild = interaction.guild
    user = interaction.user
    code = norm_code(raw_code)

    async def reply(embed: discord.Embed):
        await interaction.response.send_message(embed=embed, ephemeral=True)

    if not valid_code(code):
        return await reply(err("That code isn't valid. Codes are exactly 4 letters or numbers."))

    async with purchase_lock:  # evita compras duplicadas/concorrentes
        data = gdata(guild.id)
        item = data["items"].get(code)
        if not item:
            return await reply(err(f"There's no item with the code `{code}`."))
        if item["stock"] is not None and item["stock"] <= 0:
            return await reply(err(f"**{item['name']}** is sold out."))

        balance = data["balances"].get(str(user.id), 0)
        if balance < item["price"]:
            return await reply(
                err(
                    f"You don't have enough coins. **{item['name']}** costs {fmt(item['price'])} "
                    f"and you have {fmt(balance)}."
                )
            )

        role = None
        if item.get("role_id"):
            role = guild.get_role(item["role_id"])
            if role is None or not role.is_assignable():
                return await reply(err("I can't hand out the role for this item right now. Ask a staff member."))
            if role in user.roles:
                return await reply(err("You already have the role that comes with this item."))

        # debita saldo/estoque
        data["balances"][str(user.id)] = balance - item["price"]
        if item["stock"] is not None:
            item["stock"] -= 1
        save_db()

        if role:
            try:
                await user.add_roles(role, reason=f"Compra do item {code} na loja")
            except Exception as e:
                # estorna se falhar a entrega
                data["balances"][str(user.id)] += item["price"]
                if item["stock"] is not None:
                    item["stock"] += 1
                save_db()
                print("Falha ao dar cargo:", e)
                return await reply(err("Something went wrong giving you the role. You weren't charged."))

        inv = data["inventory"].setdefault(str(user.id), {})
        inv[code] = inv.get(code, 0) + 1
        item["sold"] = item.get("sold", 0) + 1
        save_db()
        new_balance = data["balances"][str(user.id)]

    msg = f"You bought **{item['name']}** for {fmt(item['price'])} coins. You have {fmt(new_balance)} left."
    msg += f"\n{role.mention} has been added to your roles." if role else "\nA staff member will get your item to you soon."
    await reply(ok(msg))

    # log para os admins
    log_id = data["settings"].get("log_channel_id")
    if log_id:
        ch = guild.get_channel(log_id)
        if ch is not None:
            emb = discord.Embed(color=0x5865F2, title="🧾 Nova compra", timestamp=discord.utils.utcnow())
            emb.add_field(name="Comprador", value=f"{user.mention} (`{user.id}`)")
            emb.add_field(name="Item", value=f"{item['name']} (`{code}`)")
            emb.add_field(name="Preco", value=f"{COIN} {fmt(item['price'])}")
            try:
                await ch.send(embed=emb, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass


# ============================================================
# PAINEL (botoes persistentes) + MODAL
# ============================================================
class BuyModal(discord.ui.Modal, title="Buy an item"):
    code = discord.ui.TextInput(
        label="Item code (4 letters or numbers)",
        placeholder="e.g. A1B2",
        min_length=4,
        max_length=4,
        required=True,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await do_purchase(interaction, str(self.code.value))


class PanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # persistente

    @discord.ui.button(label="Shop", style=discord.ButtonStyle.primary, custom_id="panel:shop")
    async def shop(self, interaction: discord.Interaction, _: discord.ui.Button):
        data = gdata(interaction.guild.id)
        await interaction.response.send_message(embed=shop_embed(data), ephemeral=True)

    @discord.ui.button(label="Balance", style=discord.ButtonStyle.secondary, custom_id="panel:balance")
    async def balance(self, interaction: discord.Interaction, _: discord.ui.Button):
        data = gdata(interaction.guild.id)
        bal = data["balances"].get(str(interaction.user.id), 0)
        emb = discord.Embed(color=YELLOW, description=f"You have **{fmt(bal)}** coins.")
        await interaction.response.send_message(embed=emb, ephemeral=True)

    @discord.ui.button(label="Buy", style=discord.ButtonStyle.success, custom_id="panel:buy")
    async def buy(self, interaction: discord.Interaction, _: discord.ui.Button):
        await interaction.response.send_modal(BuyModal())

    @discord.ui.button(label="Inventory", style=discord.ButtonStyle.secondary, custom_id="panel:inv")
    async def inventory(self, interaction: discord.Interaction, _: discord.ui.Button):
        data = gdata(interaction.guild.id)
        inv = data["inventory"].get(str(interaction.user.id), {})
        emb = discord.Embed(color=YELLOW, title="Your inventory")
        if not inv:
            emb.description = "You haven't bought anything yet."
        else:
            lines = []
            for code, qty in inv.items():
                name = data["items"].get(code, {}).get("name", "(removed item)")
                lines.append(f"{qty}x **{name}** · `{code}`")
            emb.description = "\n".join(lines)[:4000]
        await interaction.response.send_message(embed=emb, ephemeral=True)


def panel_embed() -> discord.Embed:
    return discord.Embed(
        color=YELLOW,
        title="Yatta's Chests",
        description=(
            "Got coins burning a hole in your pocket? Have a look at what's in stock, "
            "then hit **Buy** and punch in the 4-character code next to the item you want.\n\n"
            "Not sure how many coins you've got? **Balance** has you covered."
        ),
    )


# ============================================================
# BOT + COMANDOS (somente staff)
# ============================================================
class StaffTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(embed=err("Use dentro de um servidor."), ephemeral=True)
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message(
                embed=err("Voce precisa da permissao **Gerenciar Servidor** (ou superior) para usar este comando."),
                ephemeral=True,
            )
            return False
        return True


class ShopBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True  # privilegiado: ative no Developer Portal
        super().__init__(intents=intents)
        self.tree = StaffTree(self)

    async def setup_hook(self):
        self.add_view(PanelView())
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            print(f"Comandos sincronizados no servidor {GUILD_ID}")
        else:
            await self.tree.sync()
            print("Comandos globais sincronizados (podem demorar para aparecer).")

    async def on_ready(self):
        print(f"Online como {self.user} ({self.user.id})")


bot = ShopBot()
tree = bot.tree
MANAGE = dict(manage_guild=True)


@tree.command(name="enviarpainel", description="Envia o painel da loja de chests em um canal")
@app_commands.describe(canal="Canal onde o painel sera enviado (padrao: o canal atual)")
@app_commands.default_permissions(**MANAGE)
@app_commands.guild_only()
async def enviarpainel(interaction: discord.Interaction, canal: discord.TextChannel | None = None):
    canal = canal or interaction.channel
    try:
        await canal.send(embed=panel_embed(), view=PanelView())
    except discord.HTTPException:
        return await interaction.response.send_message(
            embed=err(f"Nao consegui enviar mensagens em {canal.mention}. Verifique minhas permissoes."),
            ephemeral=True,
        )
    await interaction.response.send_message(embed=ok(f"Painel enviado em {canal.mention}."), ephemeral=True)


@tree.command(name="darmoedas", description="Da moedas para membros do servidor")
@app_commands.describe(
    quantidade="Quantidade EXATA de moedas que cada pessoa recebe",
    alvo="Quem vai receber",
    pessoas="Quantas pessoas aleatorias vao receber (use com alvo = aleatorias)",
    usuario="Usuario (use com alvo = usuario especifico)",
)
@app_commands.choices(
    alvo=[
        app_commands.Choice(name="Todos do servidor", value="todos"),
        app_commands.Choice(name="Pessoas aleatorias", value="aleatorios"),
        app_commands.Choice(name="Um usuario especifico", value="usuario"),
    ]
)
@app_commands.default_permissions(**MANAGE)
@app_commands.guild_only()
async def darmoedas(
    interaction: discord.Interaction,
    quantidade: app_commands.Range[int, 1, MAX_COINS],
    alvo: app_commands.Choice[str],
    pessoas: app_commands.Range[int, 1] | None = None,
    usuario: discord.Member | None = None,
):
    guild = interaction.guild
    data = gdata(guild.id)
    mode = alvo.value

    if mode == "usuario":
        if usuario is None:
            return await interaction.response.send_message(embed=err("Informe o **usuario**."), ephemeral=True)
        if usuario.bot:
            return await interaction.response.send_message(
                embed=err("Nao da para dar moedas a bots."), ephemeral=True
            )
        targets = [usuario.id]
        await interaction.response.defer()
    else:
        if mode == "aleatorios" and not pessoas:
            return await interaction.response.send_message(
                embed=err("Informe quantas **pessoas** aleatorias devem receber."), ephemeral=True
            )
        await interaction.response.defer()
        humans = [m.id async for m in guild.fetch_members(limit=None) if not m.bot]
        if not humans:
            return await interaction.followup.send(embed=err("Nenhum membro encontrado."))
        if mode == "todos":
            targets = humans
        else:
            targets = random.sample(humans, min(pessoas, len(humans)))

    for uid in targets:
        key = str(uid)
        data["balances"][key] = data["balances"].get(key, 0) + quantidade
    save_db()

    if mode == "todos":
        desc = f"🎁 **{fmt(len(targets))}** membros receberam {COIN} **{fmt(quantidade)}** moedas cada!"
    elif mode == "usuario":
        desc = f"🎁 <@{targets[0]}> recebeu {COIN} **{fmt(quantidade)}** moedas!"
    else:
        shown = ", ".join(f"<@{u}>" for u in targets[:25])
        extra = f" e mais {len(targets) - 25}…" if len(targets) > 25 else ""
        desc = (
            f"🎲 **{fmt(len(targets))}** pessoas aleatorias receberam "
            f"{COIN} **{fmt(quantidade)}** moedas cada!\n{shown}{extra}"
        )

    await interaction.followup.send(
        embed=discord.Embed(color=0x57F287, description=desc),
        allowed_mentions=discord.AllowedMentions.none(),
    )


# ---------- /item ----------
item_group = app_commands.Group(
    name="item",
    description="Gerencia os itens da loja",
    default_permissions=discord.Permissions(**MANAGE),
    guild_only=True,
)


@item_group.command(name="adicionar", description="Adiciona um item a loja")
@app_commands.describe(
    nome="Nome do item",
    preco="Preco em moedas",
    codigo="Codigo de 4 letras/numeros (se vazio, o bot gera um)",
    estoque="Estoque limitado (se vazio, e ilimitado)",
    cargo="Cargo entregue automaticamente na compra (opcional)",
    descricao="Descricao curta",
)
async def item_adicionar(
    interaction: discord.Interaction,
    nome: app_commands.Range[str, 1, 50],
    preco: app_commands.Range[int, 1, MAX_COINS],
    codigo: app_commands.Range[str, 4, 4] | None = None,
    estoque: app_commands.Range[int, 1] | None = None,
    cargo: discord.Role | None = None,
    descricao: app_commands.Range[str, 0, 100] | None = None,
):
    guild = interaction.guild
    data = gdata(guild.id)

    if codigo:
        code = norm_code(codigo)
        if not valid_code(code):
            return await interaction.response.send_message(
                embed=err("O codigo deve ter exatamente **4 letras ou numeros** (sem espacos/simbolos)."),
                ephemeral=True,
            )
        if code in data["items"]:
            return await interaction.response.send_message(
                embed=err(f"O codigo `{code}` ja esta em uso por **{data['items'][code]['name']}**."),
                ephemeral=True,
            )
    else:
        code = gen_code(data["items"])
        if not code:
            return await interaction.response.send_message(
                embed=err("Nao foi possivel gerar um codigo livre."), ephemeral=True
            )

    if cargo is not None and not cargo.is_assignable():
        return await interaction.response.send_message(
            embed=err(
                "Nao consigo entregar esse cargo. Ele precisa estar **abaixo do cargo do bot** "
                "(e nao pode ser @everyone ou de integracao)."
            ),
            ephemeral=True,
        )

    data["items"][code] = {
        "code": code,
        "name": nome.strip(),
        "price": preco,
        "description": (descricao or "").strip(),
        "stock": estoque,
        "role_id": cargo.id if cargo else None,
        "sold": 0,
        "created_by": interaction.user.id,
    }
    save_db()
    await interaction.response.send_message(
        embed=ok(f"Item adicionado!\n\n{item_line(data['items'][code])}"), ephemeral=True
    )


@item_group.command(name="remover", description="Remove um item da loja")
@app_commands.describe(codigo="Codigo do item")
async def item_remover(interaction: discord.Interaction, codigo: app_commands.Range[str, 4, 4]):
    data = gdata(interaction.guild.id)
    code = norm_code(codigo)
    item = data["items"].pop(code, None)
    if not item:
        return await interaction.response.send_message(
            embed=err(f"Nenhum item com o codigo `{code}`."), ephemeral=True
        )
    save_db()
    await interaction.response.send_message(
        embed=ok(f"Item **{item['name']}** (`{code}`) removido da loja."), ephemeral=True
    )


@item_group.command(name="listar", description="Lista todos os itens da loja")
async def item_listar(interaction: discord.Interaction):
    await interaction.response.send_message(embed=shop_embed(gdata(interaction.guild.id)), ephemeral=True)


tree.add_command(item_group)


# ---------- /configurar ----------
config_group = app_commands.Group(
    name="configurar",
    description="Configuracoes do bot",
    default_permissions=discord.Permissions(**MANAGE),
    guild_only=True,
)


@config_group.command(name="logs", description="Define o canal onde as compras serao registradas")
@app_commands.describe(canal="Canal de logs de compras")
async def config_logs(interaction: discord.Interaction, canal: discord.TextChannel):
    data = gdata(interaction.guild.id)
    data["settings"]["log_channel_id"] = canal.id
    save_db()
    await interaction.response.send_message(
        embed=ok(f"As compras serao registradas em {canal.mention}."), ephemeral=True
    )


tree.add_command(config_group)


# ============================================================
# TRATAMENTO DE ERROS
# ============================================================
@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    print("Erro no comando:", repr(error))
    payload = dict(embed=err("Ocorreu um erro inesperado."), ephemeral=True)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(**payload)
        else:
            await interaction.response.send_message(**payload)
    except Exception:
        pass


# ============================================================
# MAIN
# ============================================================
if __name__ == "__main__":
    if TOKEN == "MTU3Njk3NzYzODMyNzU4NjgyNg.GQO4Zd.waTc4AngSnp9q5d_WXkTCWR1ZVpSu5jyuN-bBU":
        raise SystemExit("Defina o token: variavel DISCORD_TOKEN ou edite TOKEN no topo do arquivo.")
    load_db()
    bot.run(TOKEN)
