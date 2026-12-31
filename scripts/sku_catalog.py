#!/usr/bin/env python3
"""Cadastro de SKUs da Shopify (data/shopify/sku-catalog.json): para cada SKU de variante,
o tipo de produto, o tipo de couro, o bico e o modelo do produto dono da variante.

Os pedidos do Olist Tiny trazem o `codigo` de cada item, que é o mesmo SKU das variantes da
Shopify. Assim um item do Mercado Livre herda o tipo e o couro do produto da Shopify, em vez
de depender do título do anúncio.

Atributos (vêm das tags e do productType do produto):
    tipo     productType (ex.: Botina, Carteira)
    couro    tag "Tipo de Couro: Avestruz Cheio"
    bico     tag "Bico: Redondo"
    modelo   código de modelo (ex.: ST3031) em tag ou título

Quando o mesmo SKU aparece em mais de um produto (há produtos antigos duplicados), vence o
produto com tag de couro ou bico; no empate, o primeiro.

Uso:
    python3 scripts/sku_catalog.py --fetch                 # Admin API (SHOPIFY_STORE_DOMAIN, SHOPIFY_ADMIN_TOKEN)
    python3 scripts/sku_catalog.py --from-file resposta.json [...]   # respostas GraphQL já salvas

Sem o catálogo, fetch_olist.py classifica pelo título (ver classify_title).
"""
import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone

OUT = "data/shopify/sku-catalog.json"
QUERY = """query Products($first: Int!, $after: String) {
  products(first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { id title productType tags status variants(first: 100) { nodes { sku } } }
  }
}"""
MODEL_RE = re.compile(r"\b(ST\s?\d{3,4}[A-Z]?|\d{4}-\d{2})\b")
LEATHER_TAG = re.compile(r"^tipo de couro\s*:\s*(.+)$", re.I)
TOE_TAG = re.compile(r"^bico\s*:?\s*(.+)$", re.I)


def fold(s):
    return "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(c) != "Mn")


def attributes(product):
    """Atributos de um produto da Shopify, a partir de productType, tags e título."""
    tags = product.get("tags") or []
    couro = toe = None
    for tag in tags:
        m = LEATHER_TAG.match(tag.strip())
        if m and not couro:
            couro = m.group(1).strip()
        m = TOE_TAG.match(tag.strip())
        if m and not toe and not tag.strip().lower().startswith("bico de"):
            toe = m.group(1).strip().title()
    model = None
    for src in [t for t in tags] + [product.get("title") or ""]:
        m = MODEL_RE.search(src.upper())
        if m:
            model = m.group(1).replace(" ", "")
            break
    return {"tipo": (product.get("productType") or "").strip() or None,
            "couro": couro, "bico": toe, "modelo": model,
            "produto": product.get("title") or ""}


def build(products):
    """{sku: atributos}. Em SKU repetido, prefere o produto com couro ou bico cadastrados."""
    catalog = {}
    for p in products:
        attrs = attributes(p)
        score = (1 if attrs["couro"] else 0) + (1 if attrs["bico"] else 0)
        for v in (p.get("variants") or {}).get("nodes", []):
            sku = (v.get("sku") or "").strip()
            if not sku:
                continue
            old = catalog.get(sku)
            if old is None or score > old["_score"]:
                catalog[sku] = {**attrs, "_score": score}
    for v in catalog.values():
        v.pop("_score", None)
    return catalog


def classify_title(title):
    """Fallback pelo título quando o SKU não está no catálogo. Regras montadas a partir do
    vocabulário das tags da Shopify (tipo de produto, tipo de couro)."""
    t = fold(title)
    tipo = next((lab for pat, lab in TYPES if re.search(pat, t)), None)
    couro = next((lab for pat, lab in LEATHER if re.search(pat, t)), None)
    return {"tipo": tipo, "couro": couro}


LEATHER = [
    (r"avestruz\s+cheio|avestruz\s+cheia|cheio\s+de\s+avestruz|\bav\s+cheio\b|\bav\s+can\b|\bcheio\b", "Avestruz Cheio"),
    (r"avestruz\s+liso|avestruz\s+lisa|liso\s+de\s+avestruz|\bliso\b", "Avestruz Liso"),
    (r"canela", "Canela de Avestruz"),
    (r"pelica", "Pelica de Carneiro"),
    (r"bovino", "Bovino"),
    (r"avestruz", "Avestruz (sem tipo)"),
]
TYPES = [
    (r"\bbotina\b", "Botina"), (r"\bbota\b", "Bota"), (r"\bcoturno\b", "Coturno"),
    (r"\bcarteira\b", "Carteira"), (r"porta\s+moeda", "Porta Moedas"),
    (r"porta\s+passaporte", "Porta Passaporte"), (r"porta\s+vinho", "Porta Vinho"),
    (r"\bbolsa\b|\bbucket\b|\btiracolo\b", "Bolsa"), (r"\bmochila\b", "Mochila"),
    (r"necessaire", "Necessaire"), (r"\bcinto\b", "Cinto"), (r"mocassim", "Mocassim"),
    (r"sapato", "Sapato"), (r"sandalia", "Sandália"), (r"\btenis\b", "Tênis"),
    (r"chinelo", "Chinelo"), (r"chapeu", "Chapéu"), (r"\bbone\b", "Boné"),
    (r"colete", "Colete"), (r"camiseta|\bcamisa\b|\bpolo\b", "Vestuário"),
    (r"\bcalca\b", "Calça"), (r"\bmeia\b", "Meia"), (r"fivela", "Fivela"),
    (r"\bfaca\b|canivete", "Faca/Canivete"), (r"suplemento|emporio", "Suplemento"),
    (r"oleo de avestruz|\boleo\b", "Óleo de Avestruz"), (r"banha", "Banha de Avestruz"),
    (r"casca de ovo|suporte", "Decoração (ovo)"), (r"creme para couro", "Cuidado do couro"),
    (r"\bkit\b", "Kit"),
]


def products_from_graphql(payload):
    data = payload.get("data", payload)
    return data["products"]["nodes"]


def fetch_all():
    """Pagina todos os produtos pela Admin API (mesmo cliente do fetch_shopify.py)."""
    domain = os.environ.get("SHOPIFY_STORE_DOMAIN")
    token = os.environ.get("SHOPIFY_ADMIN_TOKEN")
    if not domain or not token:
        sys.exit("defina SHOPIFY_STORE_DOMAIN e SHOPIFY_ADMIN_TOKEN")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from fetch_shopify import graphql
    nodes, after = [], None
    while True:
        data = graphql(domain, token, QUERY, {"first": 100, "after": after})["products"]
        nodes.extend(data["nodes"])
        if not data["pageInfo"]["hasNextPage"]:
            return nodes
        after = data["pageInfo"]["endCursor"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true", help="busca os produtos na Admin API")
    ap.add_argument("--from-file", nargs="+", help="respostas GraphQL salvas (JSON)")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    if not args.fetch and not args.from_file:
        ap.error("use --fetch ou --from-file")
    nodes = []
    if args.fetch:
        nodes.extend(fetch_all())
    for path in args.from_file or []:
        nodes.extend(products_from_graphql(json.load(open(path, encoding="utf-8"))))
    catalog = build(nodes)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": datetime.now(timezone.utc).isoformat(), "products": len(nodes),
                   "skus": catalog}, fh, ensure_ascii=False, indent=1, sort_keys=True)
    com_couro = sum(1 for v in catalog.values() if v["couro"])
    print(f"{args.out}: {len(nodes)} produtos, {len(catalog)} SKUs ({com_couro} com tipo de couro)")


if __name__ == "__main__":
    main()
