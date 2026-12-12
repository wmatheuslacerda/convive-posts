"""Monitor diário dos concorrentes no Instagram (API oficial da Meta, Business Discovery).

Lê concorrentes/perfis.json, busca perfil + últimos posts de cada concorrente e:
  - atualiza concorrentes/posts.csv   (um post por linha, métricas mais recentes)
  - atualiza concorrentes/seguidores.csv (um registro por perfil por dia)
  - escreve concorrentes/relatorio.md (resumo do dia)
  - envia o resumo por WhatsApp e e-mail, se os segredos existirem.

Business Discovery só funciona na "API do Instagram com login do Facebook"
(graph.facebook.com), com token do Facebook que tenha instagram_basic,
instagram_manage_insights e pages_read_engagement. O token da "API com login do
Instagram" (graph.instagram.com, usado no publicar.py) não serve.

Segredos/variáveis:
  FB_TOKEN        token do Facebook (obrigatório)
  FB_IG_USER_ID   id da conta Instagram do @convivetecnologia no Facebook Login (opcional,
                  descoberto sozinho pelo token se faltar)
  WA_TOKEN, WA_PHONE_ID, WA_TO, WA_TEMPLATE (opcional)  -> WhatsApp Cloud API
  SMTP_USER, SMTP_PASS, EMAIL_TO (opcional)             -> e-mail via Gmail
  PLANILHA_URL (opcional) -> link da planilha citado nas mensagens
"""
import csv
import json
import os
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path

API = "https://graph.facebook.com/v21.0"
PASTA = Path("concorrentes")
BRT = timezone(timedelta(hours=-3))
CAMPOS_POST = ["id", "caption", "media_type", "media_product_type", "timestamp",
               "like_count", "comments_count", "permalink"]
COLS_POSTS = ["id", "perfil", "usuario", "data", "formato", "curtidas", "comentarios",
              "visualizacoes", "engajamento_pct", "legenda", "link", "atualizado_em"]
COLS_SEG = ["data", "perfil", "usuario", "seguidores", "posts"]


def env(nome, padrao=""):
    return os.environ.get(nome, padrao).strip().strip("\"'")


def get(caminho, params, token):
    url = f"{API}/{caminho}?" + urllib.parse.urlencode({**params, "access_token": token})
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code}: {e.read().decode()[:400]}")


def descobrir_ig_id(token):
    contas = get("me/accounts", {"fields": "name,instagram_business_account{id,username}"}, token)
    for pagina in contas.get("data", []):
        ig = pagina.get("instagram_business_account")
        if ig:
            print(f"Conta usada: @{ig.get('username')} (Página: {pagina.get('name')})")
            return ig["id"]
    raise RuntimeError("Nenhuma Página do Facebook com Instagram profissional ligado a este token.")


def buscar(ig_id, usuario, token, com_views=True):
    campos = CAMPOS_POST + (["view_count"] if com_views else [])
    fields = (f"business_discovery.username({usuario})"
              f"{{username,name,followers_count,media_count,"
              f"media.limit(30){{{','.join(campos)}}}}}")
    try:
        return get(ig_id, {"fields": fields}, token)["business_discovery"]
    except RuntimeError as e:
        if com_views and "view_count" in str(e):
            return buscar(ig_id, usuario, token, com_views=False)
        raise


def formato(m):
    if m.get("media_product_type") == "REELS":
        return "Reels"
    return {"CAROUSEL_ALBUM": "Carrossel", "VIDEO": "Vídeo", "IMAGE": "Imagem"}.get(
        m.get("media_type"), m.get("media_type", ""))


def ler_csv(arq):
    if not arq.exists():
        return []
    with arq.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def gravar_csv(arq, cols, linhas):
    with arq.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(linhas)


def num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def coletar(perfis, ig_id, token, agora):
    posts, seg, erros = {}, [], []
    for p in perfis:
        try:
            d = buscar(ig_id, p["usuario"], token)
        except Exception as e:  # um perfil com erro não derruba os outros
            erros.append(f"{p['nome']} (@{p['usuario']}): {e}")
            continue
        seguidores = d.get("followers_count") or 0
        seg.append({"data": agora.strftime("%Y-%m-%d"), "perfil": p["nome"],
                    "usuario": p["usuario"], "seguidores": seguidores,
                    "posts": d.get("media_count", "")})
        for m in d.get("media", {}).get("data", []):
            curt, com = num(m.get("like_count")), num(m.get("comments_count")) or 0
            interacoes = (curt or 0) + com
            eng = round(100 * interacoes / seguidores, 3) if seguidores else ""
            data = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(BRT)
            posts[m["id"]] = {
                "id": m["id"], "perfil": p["nome"], "usuario": p["usuario"],
                "data": data.strftime("%Y-%m-%d %H:%M"), "formato": formato(m),
                "curtidas": "" if curt is None else curt, "comentarios": com,
                "visualizacoes": m.get("view_count", ""), "engajamento_pct": eng,
                "legenda": " ".join((m.get("caption") or "").split())[:300],
                "link": m.get("permalink", ""),
                "atualizado_em": agora.strftime("%Y-%m-%d %H:%M"),
            }
        time.sleep(1)
    return posts, seg, erros


def montar_relatorio(novos_posts, todos, seg_hoje, seg_antes, agora, erros, planilha):
    dia = agora.strftime("%d/%m/%Y")
    limite_24h = (agora - timedelta(hours=26)).strftime("%Y-%m-%d %H:%M")
    limite_7d = (agora - timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    novos = sorted([p for p in todos if p["data"] >= limite_24h], key=lambda p: p["data"])
    semana = [p for p in todos if p["data"] >= limite_7d and p["engajamento_pct"] != ""]
    top = sorted(semana, key=lambda p: float(p["engajamento_pct"]), reverse=True)[:5]

    linhas = [f"*Concorrentes no Instagram, {dia}*", ""]
    linhas.append(f"*Posts nas últimas 24h ({len(novos)})*")
    if not novos:
        linhas.append("Nenhum concorrente postou.")
    for p in novos:
        linhas.append(f"- {p['perfil']} · {p['formato']} · {p['curtidas'] or 'curtidas ocultas'} curt. · "
                      f"{p['comentarios']} coment. — {p['legenda'][:90]} {p['link']}")
    linhas += ["", "*O que mais engajou nos últimos 7 dias*"]
    if not top:
        linhas.append("Sem dados suficientes ainda.")
    for i, p in enumerate(top, 1):
        linhas.append(f"{i}. {p['perfil']} · {p['formato']} · {str(p['engajamento_pct']).replace('.', ',')}% "
                      f"({p['curtidas'] or 0} curt., {p['comentarios']} coment.) — "
                      f"{p['legenda'][:80]} {p['link']}")
    antes = {s["usuario"]: num(s["seguidores"]) for s in seg_antes}
    mudancas = []
    for s in seg_hoje:
        a = antes.get(s["usuario"])
        if a is not None and num(s["seguidores"]) is not None and num(s["seguidores"]) != a:
            dif = num(s["seguidores"]) - a
            mudancas.append(f"{s['perfil']} {'+' if dif > 0 else ''}{dif}")
    if mudancas:
        linhas += ["", "*Seguidores desde ontem:* " + ", ".join(mudancas)]
    if erros:
        linhas += ["", "*Não consegui ler:* " + "; ".join(e.split(':')[0] for e in erros)]
    if planilha:
        linhas += ["", f"Planilha completa: {planilha}"]
    return "\n".join(linhas), novos, top


def enviar_whatsapp(texto, novos, top, agora, planilha):
    tok, phone, para = env("WA_TOKEN"), env("WA_PHONE_ID"), env("WA_TO")
    if not (tok and phone and para):
        print("WhatsApp: segredos ausentes, pulei.")
        return
    template = env("WA_TEMPLATE")
    if template:  # mensagem fora da janela de 24h precisa de modelo aprovado
        destaque = f"{top[0]['perfil']} ({top[0]['formato']}, {str(top[0]['engajamento_pct']).replace('.', ',')}%)" if top else "nenhum"
        params = [agora.strftime("%d/%m"), str(len(novos)), destaque, planilha or "-"]
        corpo = {"messaging_product": "whatsapp", "to": para, "type": "template",
                 "template": {"name": template, "language": {"code": env("WA_TEMPLATE_LANG", "pt_BR")},
                              "components": [{"type": "body", "parameters": [
                                  {"type": "text", "text": " ".join(v.split())[:200]} for v in params]}]}}
    else:
        corpo = {"messaging_product": "whatsapp", "to": para, "type": "text",
                 "text": {"body": texto[:4000], "preview_url": False}}
    req = urllib.request.Request(
        f"https://graph.facebook.com/v21.0/{phone}/messages", data=json.dumps(corpo).encode(),
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        print("WhatsApp enviado:", r.status)


def enviar_email(texto, agora):
    user, senha, para = env("SMTP_USER"), env("SMTP_PASS"), env("EMAIL_TO")
    if not (user and senha and para):
        print("E-mail: segredos ausentes, pulei.")
        return
    msg = MIMEText(texto.replace("*", ""), "plain", "utf-8")
    msg["Subject"] = f"Concorrentes no Instagram, {agora.strftime('%d/%m/%Y')}"
    msg["From"], msg["To"] = user, para
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(user, senha)
        s.send_message(msg)
    print("E-mail enviado.")


def main():
    token = env("FB_TOKEN")
    if not token:
        print("FB_TOKEN ausente: configure o segredo para o monitor funcionar.")
        sys.exit(1)
    agora = datetime.now(BRT)
    perfis = json.loads((PASTA / "perfis.json").read_text(encoding="utf-8"))["perfis"]
    ig_id = env("FB_IG_USER_ID") or descobrir_ig_id(token)

    novos_posts, seg_hoje, erros = coletar(perfis, ig_id, token, agora)
    for e in erros:
        print("ERRO", e, file=sys.stderr)
    if not seg_hoje:
        sys.exit("Nenhum perfil lido. Verifique o token.")

    arq_posts, arq_seg = PASTA / "posts.csv", PASTA / "seguidores.csv"
    antigos = {p["id"]: p for p in ler_csv(arq_posts)}
    antigos.update(novos_posts)
    todos = sorted(antigos.values(), key=lambda p: p["data"], reverse=True)
    gravar_csv(arq_posts, COLS_POSTS, todos)

    hist = ler_csv(arq_seg)
    hoje = agora.strftime("%Y-%m-%d")
    anteriores = [s for s in hist if s["data"] < hoje]
    ultimo_dia = max((s["data"] for s in anteriores), default=None)
    seg_antes = [s for s in anteriores if s["data"] == ultimo_dia]
    hist = [s for s in hist if s["data"] != hoje] + seg_hoje
    gravar_csv(arq_seg, COLS_SEG, sorted(hist, key=lambda s: (s["data"], s["perfil"]), reverse=True))

    planilha = env("PLANILHA_URL")
    texto, novos, top = montar_relatorio(novos_posts, todos, seg_hoje, seg_antes, agora, erros, planilha)
    (PASTA / "relatorio.md").write_text(texto + "\n", encoding="utf-8")
    print(texto)

    falhou = False
    for envio in (lambda: enviar_whatsapp(texto, novos, top, agora, planilha), lambda: enviar_email(texto, agora)):
        try:
            envio()
        except Exception as e:
            falhou = True
            print("ERRO no envio:", e, file=sys.stderr)
    if falhou:
        sys.exit(1)


if __name__ == "__main__":
    main()
