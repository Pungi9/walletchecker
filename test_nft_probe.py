"""Az NFT-próba tesztjei – hálózat és API kulcs nélkül, szimulált válaszokkal."""

import unittest
from unittest import mock

import fetch
import nft_probe

KEY, OSKEY = "titkos-alchemy", "titkos-opensea"
A = "0x" + "a" * 40
GOOD, SPAM = "0x" + "1" * 40, "0x" + "2" * 40
E, B, L = "eth-mainnet", "base-mainnet", "linea-mainnet"


class Fake(fetch.Alchemy):
    def _http(self, method, url, body=None):
        network = url.split("//")[1].split(".")[0]
        if network == B:
            return 403, '{"error": "not enabled %s"}' % KEY
        if "/getNFTsForOwner" in url:
            assert "excludeFilters" not in url
            if network == L:
                return 400, "unsupported %s" % KEY
            return 200, {"totalCount": 2, "ownedNfts": [
                {"contract": {"address": GOOD, "isSpam": False, "openSeaMetadata":
                              {"floorPrice": 0.1, "collectionName": "Jó NFT"}},
                 "tokenType": "ERC1155", "tokenId": "1"},
                {"contract": {"address": SPAM, "isSpam": True}, "tokenType": "ERC721",
                 "tokenId": "2"}]}
        incoming = "toAddress" in body["params"][0]
        items = [{"rawContract": {"address": GOOD}}] if incoming and network == E else []
        return 200, {"jsonrpc": "2.0", "id": 1, "result": {"transfers": items}}


def fake_opensea(method, url, key):
    assert key == OSKEY and key not in url
    if url.endswith("/chains"):
        return 200, {"chains": [{"chain": "ethereum"}]}
    if "/contract/" in url:
        return 200, {"collection": "jo-nft"}
    if url.endswith("/stats"):
        return 200, {"total": {"floor_price": 0.2, "floor_price_symbol": "ETH"}}
    return 200, {"offers": [{}, {}]}


class ProbeTest(unittest.TestCase):
    def test_report(self):
        db = fetch.open_db(":memory:")
        config = {"wallets": [("Fő", A)]}
        chains = [(E, "Ethereum", "ETH"), (B, "Base", "ETH"), (L, "Linea", "ETH")]
        lines = []
        with mock.patch.object(nft_probe, "opensea_http", fake_opensea), \
                mock.patch.object(nft_probe.time, "sleep", lambda s: None):
            nft_probe.run(Fake(KEY, db, 10 ** 9, pause=0), db, config, chains, OSKEY, lines.append)
        text = "\n".join(lines)
        self.assertIn("ok, 2 darab, 1 nem spam kollekció (az első lapon 1 ERC-1155)", text)
        self.assertIn("2/2 darabnál van mező, ebből 1 spam", text)
        self.assertIn("1 bejövő, 0 kimenő", text)
        self.assertIn("floor 0.2 ETH, kollekciós ajánlat 2 db", text)
        self.assertIn("NFT-lista: tiltva", text)
        self.assertIn("NFT-lista: nem megy (400", text)
        for secret in (KEY, OSKEY, A):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
