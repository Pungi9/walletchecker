#!/usr/bin/env python3
"""NFT-próba (a terv 0. lépése): melyik láncon milyen NFT-adat érhető el a kulcsaiddal.

Használat (a fetch.py melletti mappából):
    python3 nft_probe.py                     # ha van OPENSEA_API_KEY a .env-ben, azt is kipróbálja
    python3 nft_probe.py --opensea-instant   # ideiglenes ingyenes OpenSea kulcsot kér erre a futásra
    python3 nft_probe.py --chains eth-mainnet,monad-mainnet

Csak olvas. Az eredményt kiírja, és az nft_probe.txt fájlba is menti (cím és kulcs nélkül).
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import fetch

# Becslés compute unitban, csak a havi keret könyveléséhez.
fetch.CU.setdefault("nft", 500)

OPENSEA = "https://api.opensea.io/api/v2"
# Alchemy hálózatnév → az OpenSea lehetséges láncnevei; a /chains válasza dönti el, melyik él.
OPENSEA_NAMES = {
    "eth-mainnet": ("ethereum",), "base-mainnet": ("base",), "arb-mainnet": ("arbitrum",),
    "opt-mainnet": ("optimism",), "polygon-mainnet": ("polygon", "matic"),
    "bnb-mainnet": ("bsc", "bnb"), "avax-mainnet": ("avalanche",), "monad-mainnet": ("monad",),
    "linea-mainnet": ("linea",), "gnosis-mainnet": ("gnosis",), "robinhood-mainnet": ("robinhood",),
}
SAMPLES = 3     # láncenként ennyi kollekcióra kérünk floor árat


# --------------------------------------------------------------------------
# Hálózat (a tesztek ezt a két függvényt cserélik le)
# --------------------------------------------------------------------------

def opensea_http(method, url, key):
    """(státusz, JSON vagy None). A kulcs fejlécben megy, az URL-ben nincs benne."""
    headers = {"Accept": "application/json", "User-Agent": "tarcafigyelo/" + fetch.VERSION}
    if key:
        headers["x-api-key"] = key
    request = urllib.request.Request(url, data=b"" if method == "POST" else None,
                                     method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, ValueError, OSError):
        return 599, None


def nft_page(api, network, owner):
    """A getNFTsForOwner első lapja (legfeljebb 100 darab). Fizetős szűrőparamétert nem küld."""
    url = "https://%s.g.alchemy.com/nft/v3/%s/getNFTsForOwner?%s" % (
        network, api.api_key,
        urllib.parse.urlencode({"owner": owner, "withMetadata": "true", "pageSize": 100}))
    data = api._call("nft", "GET", url)
    if not isinstance(data, dict):
        raise fetch.ApiError(400, data)
    return data


# --------------------------------------------------------------------------
# Próbák
# --------------------------------------------------------------------------

def why(api, error):
    if error.not_enabled:
        return "tiltva"
    return "nem megy (%s: %s)" % (error.status, api.safe(error.body)[:90])


def probe_holdings(api, network, wallets):
    result = {"error": None, "total": 0, "seen": 0, "erc1155": 0, "spam_field": 0, "spam": 0,
              "floor": 0, "collections": {}}
    for _label, address in wallets:
        try:
            data = nft_page(api, network, address)
        except fetch.ApiError as error:
            if error.fatal:
                raise
            result["error"] = why(api, error)
            return result
        items = data.get("ownedNfts") or []
        result["total"] += data.get("totalCount") or len(items)
        result["seen"] += len(items)
        for item in items:
            contract = item.get("contract") or {}
            meta = contract.get("openSeaMetadata") or {}
            spam = contract.get("isSpam")
            if (item.get("tokenType") or contract.get("tokenType")) == "ERC1155":
                result["erc1155"] += 1
            if spam is not None:
                result["spam_field"] += 1
            is_spam = spam is True or str(spam).lower() == "true"
            result["spam"] += is_spam
            if meta.get("floorPrice") is not None:
                result["floor"] += 1
            address_ = (contract.get("address") or "").lower()
            if address_ and not is_spam:
                result["collections"].setdefault(
                    address_, meta.get("collectionName") or contract.get("name") or "?")
    return result


def probe_moves(api, network, wallets):
    result = {"error": None, "in": 0, "out": 0, "more": False, "contracts": []}
    for _label, address in wallets:
        for side, key in (("toAddress", "in"), ("fromAddress", "out")):
            params = {"fromBlock": "0x0", "toBlock": "latest", side: address,
                      "category": ["erc721", "erc1155"], "maxCount": "0x64"}
            try:
                data = api.rpc(network, "alchemy_getAssetTransfers", [params],
                               kind="transfers") or {}
            except fetch.ApiError as error:
                if error.fatal:
                    raise
                result["error"] = why(api, error)
                return result
            items = data.get("transfers") or []
            result[key] += len(items)
            result["more"] = result["more"] or bool(data.get("pageKey"))
            for item in items:
                contract = ((item.get("rawContract") or {}).get("address") or "").lower()
                if contract and contract not in result["contracts"]:
                    result["contracts"].append(contract)
    return result


def opensea_chains(key):
    """Az OpenSea által ismert láncnevek, vagy None, ha a lekérés nem sikerült."""
    status, data = opensea_http("GET", OPENSEA + "/chains", key)
    if status != 200 or not isinstance(data, dict):
        return None
    return {c.get("chain") for c in data.get("chains") or []}


def probe_opensea(key, known, network, contracts):
    """Néhány kollekcióra: slug → floor ár → van-e kollekciós ajánlat."""
    chain = next((n for n in OPENSEA_NAMES.get(network, ()) if n in known), None)
    if not chain:
        return {"chain": None, "rows": []}
    rows = []
    for contract in contracts[:SAMPLES]:
        row = {"contract": contract, "slug": None, "floor": None, "offers": None, "note": None}
        rows.append(row)
        status, data = opensea_http(
            "GET", "%s/chain/%s/contract/%s" % (OPENSEA, chain, contract), key)
        row["slug"] = (data or {}).get("collection") if status == 200 else None
        if not row["slug"]:
            row["note"] = "nincs kollekció (%s)" % status
            continue
        slug = urllib.parse.quote(row["slug"], safe="")
        status, data = opensea_http("GET", "%s/collections/%s/stats" % (OPENSEA, slug), key)
        total = (data or {}).get("total") or {}
        if status == 200 and total.get("floor_price") is not None:
            row["floor"] = (total["floor_price"], total.get("floor_price_symbol") or "")
        status, data = opensea_http("GET", "%s/offers/collection/%s" % (OPENSEA, slug), key)
        if status == 200:
            row["offers"] = len((data or {}).get("offers") or [])
        time.sleep(0.3)
    return {"chain": chain, "rows": rows}


def shown_now(db, wallets, network):
    """Hány NFT-kollekciót mutat ezen a láncon a mostani program (az utolsó frissítés alapján)."""
    marks = ",".join("?" * len(wallets))
    return db.execute(
        "SELECT COUNT(*) FROM balances WHERE source='nft' AND chain=? AND address IN (%s)" % marks,
        [network] + [address for _, address in wallets]).fetchone()[0]


def run(api, db, config, chains, opensea_key, out=print):
    wallets = config["wallets"]
    known = opensea_chains(opensea_key) if opensea_key else None
    if not opensea_key:
        out("OpenSea: nincs kulcs, ez a rész kimarad.")
    elif known is None:
        out("OpenSea: a kulcsot nem fogadta el, vagy nem érhető el; ez a rész kimarad.")

    for network, name, _symbol in chains:
        out("\n== %s ==" % name)
        out("  Most a programban: %d NFT-kollekció" % shown_now(db, wallets, network))
        held = probe_holdings(api, network, wallets)
        if held["error"]:
            out("  NFT-lista: %s" % held["error"])
        else:
            out("  NFT-lista: ok, %d darab, %d nem spam kollekció (az első lapon %d ERC-1155)"
                % (held["total"], len(held["collections"]), held["erc1155"]))
            out("  Spam-jelzés: %d/%d darabnál van mező, ebből %d spam"
                % (held["spam_field"], held["seen"], held["spam"]))
            out("  Floor a listában: %d/%d darabnál" % (held["floor"], held["seen"]))
        moves = probe_moves(api, network, wallets)
        if moves["error"]:
            out("  Mozgások: %s" % moves["error"])
        else:
            out("  Mozgások: ok, %d bejövő, %d kimenő%s"
                % (moves["in"], moves["out"], " (van még)" if moves["more"] else ""))
        if known is None:
            continue
        contracts = list(held["collections"]) or moves["contracts"]
        if not contracts:
            out("  OpenSea: nincs mivel kipróbálni (nincs NFT ezen a láncon)")
            continue
        market = probe_opensea(opensea_key, known, network, contracts)
        if not market["chain"]:
            out("  OpenSea: ezt a láncot nem ismeri")
        for row in market["rows"]:
            label = held["collections"].get(row["contract"]) or fetch.short(row["contract"])
            if row["note"]:
                out("  OpenSea %s: %s" % (label[:30], row["note"]))
            else:
                floor = "%s %s" % row["floor"] if row["floor"] else "nincs"
                offers = "nem kérhető le" if row["offers"] is None else "%d db" % row["offers"]
                out("  OpenSea %s: floor %s, kollekciós ajánlat %s" % (label[:30], floor, offers))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Tárcafigyelő – NFT-próba")
    parser.add_argument("--chains", help="csak ezek a láncok, vesszővel")
    parser.add_argument("--opensea-instant", action="store_true",
                        help="ideiglenes ingyenes OpenSea kulcsot kér (nem menti el)")
    parser.add_argument("--config", default=os.path.join(fetch.HERE, "config.ini"))
    parser.add_argument("--db", default=os.path.join(fetch.HERE, "tarca.sqlite3"))
    parser.add_argument("--out", default=os.path.join(fetch.HERE, "nft_probe.txt"))
    args = parser.parse_args(argv)

    fetch.ensure_config(args.config)
    config = fetch.load_config(args.config)
    chains = fetch.select_chains(config, args)
    api_key = fetch.get_api_key()
    if not api_key:
        print("Hiányzik az ALCHEMY_API_KEY a .env fájlból.")
        return 2

    env = fetch.load_env(os.path.join(fetch.HERE, ".env"))
    opensea_key = os.environ.get("OPENSEA_API_KEY") or env.get("OPENSEA_API_KEY")
    if not opensea_key and args.opensea_instant:
        status, data = opensea_http("POST", OPENSEA + "/auth/keys", None)
        opensea_key = (data or {}).get("api_key")
        if not opensea_key:
            print("Nem kaptam ideiglenes OpenSea kulcsot (%s)." % status)

    db = fetch.open_db(args.db)
    api = fetch.Alchemy(api_key, db, config["monthly_cu"])
    lines = []

    def out(text):
        print(text, flush=True)
        lines.append(text)

    code = 0
    try:
        run(api, db, config, chains, opensea_key, out)
    except fetch.BudgetExceeded:
        out("\nElfogyott a beállított havi CU-keret.")
        code = 1
    except fetch.ApiError as error:
        out("\nAz Alchemy nem fogadta el az API kulcsot (%s)." % error.status)
        code = 2
    db.close()
    with open(args.out, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    print("\nMentve: %s" % args.out)
    return code


if __name__ == "__main__":
    sys.exit(main())
