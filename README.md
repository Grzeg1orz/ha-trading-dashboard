# Trading Dashboard - add-on do Home Assistant

Wykres BTC/USD (TradingView Lightweight Charts) z naniesionymi Twoimi transakcjami **BUY (zielone) / SELL (czerwone)**
z **Revolut X** i **ByBit**, w dowolnych parach (BTC/USD, BTC/EUR, BTC/USDC, BTC/USDT ...).
Po najechaniu na znacznik pojawia się tooltip ze szczegółami (giełda, para, czas, cena, ilość, wartość, opłata, maker/taker, ID).

![dashboard](docs/screenshot.png)
![tooltip](docs/tooltip.png)

## Jak to działa

- **Kolor** znacznika = strona (zielony BUY / czerwony SELL), **kształt** = giełda (● ByBit, ■ Revolut X).
- Transakcje w innych walutach niż USD (EUR, USDC, USDT...) są **przeliczane na USD** po dziennym kursie (ECB przez Frankfurter;
  USDC/USDT/DAI traktowane jako 1:1), żeby leżały na wykresie BTC/USD. W tooltipie widać cenę oryginalną i przeliczoną.
- Świece: publiczne API Coinbase (BTC-USD) - to cena **referencyjna**, nie cena z konkretnej giełdy.
- **Historia bez retencji**: SQLite w `/data/trades.db` (kopiowany w backupach HA). Kod nigdzie nie usuwa transakcji ani świec.
  Pierwszy start pobiera `backfill_days` (domyślnie 30) wstecz; potem tylko przyrosty co `sync_interval_minutes`.
  Zwiększenie `backfill_days` dociąga starsze dane. Postęp jest zapisywany po każdym oknie, a błąd giełdy nie gubi danych.
- Dostęp tylko przez HA ingress (panel boczny "Trading"); uwierzytelnia Home Assistant.

## Instalacja

1. Repozytorium: https://github.com/Grzeg1orz/ha-trading-dashboard
2. HA -> Ustawienia -> Dodatki -> Sklep -> menu (⋮) -> Repozytoria -> dodaj URL repo.
   (Alternatywnie skopiuj katalog `trading_dashboard/` do `/addons/` na HA.)
3. Zainstaluj "Trading Dashboard", uzupełnij konfigurację, uruchom.

## Klucze API (tylko do odczytu!)

**ByBit**: API Management -> Create New Key -> uprawnienia tylko **Read-Only** (Orders/Trade history). Wpisz `bybit_api_key`, `bybit_api_secret`.
`bybit_categories`: `spot` i/lub `linear`.

**Revolut X**: wygeneruj parę kluczy Ed25519:
```
openssl genpkey -algorithm ed25519 -out revolut_private.pem
openssl pkey -in revolut_private.pem -pubout
```
Na macOS wbudowany LibreSSL nie obsługuje Ed25519 (`Algorithm ed25519 not found`). Użyj wtedy skryptu:
```
python3 -m venv .venv && .venv/bin/pip install cryptography
.venv/bin/python dev/gen_revolut_keys.py ~/revolut-keys
```
Skrypt zapisuje `revolut_private.pem` (chmod 600) i `revolut_public.pem` oraz wypisuje klucz publiczny do wklejenia w Revolut X.
Trzymaj je poza katalogiem repozytorium (jeśli zostaną w repo, `*.pem` w `.gitignore` je zignoruje).
Klucz publiczny wklej w Revolut X (web) przy tworzeniu klucza API (uprawnienia tylko do odczytu), a otrzymany 64-znakowy klucz
wpisz w `revolut_api_key`. Plik `revolut_private.pem` skopiuj do katalogu konfiguracji add-onu
(`/addon_configs/<prefix>_trading_dashboard/`, np. przez add-on Samba/SSH). Plik nigdy nie trafia do gita (`*.pem` w `.gitignore`).
`revolut_pairs`: lista par do pobrania (API Revolut X wymaga podania symbolu), np. `BTC-USD`, `BTC-EUR`, `BTC-USDC`.

## Rozwój

```
cd trading_dashboard && python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest pytest-asyncio
.venv/bin/python -m pytest              # testy (podpisy, paginacja, sync, API)
../dev/run_dev.sh .venv/bin/python      # demo bez HA: mock giełd + UI na http://127.0.0.1:8099
```

Struktura:

| Plik | Rola |
|---|---|
| `app/exchanges/base.py` | interfejs `Exchange` (`scopes()`, `fetch_window()`) |
| `app/exchanges/bybit.py`, `revolut.py` | konektory (HMAC / Ed25519) |
| `app/exchanges/__init__.py` | **tu rejestrujesz nową giełdę** |
| `app/sync.py` | backfill + synchronizacja przyrostowa |
| `app/market.py` | świece i kursy FX (cache w DB) |
| `app/db.py` | SQLite (bez kasowania danych) |
| `app/web.py` | REST API (`/api/trades`, `/api/candles`, `/api/status`, `POST /api/sync`) |
| `app/static/` | UI (`app.js`, `style.css`, biblioteka wykresu w `vendor/`) |

Dodanie giełdy: nowa klasa dziedzicząca po `Exchange` zwracająca znormalizowane `Trade`, rejestracja w `build_exchanges`, opcje w `config.yaml`.

## Ograniczenia / do wiedzy

- Wykres to Lightweight Charts (open-source TradingView), a nie pełny widget TradingView. Widget nie pozwala rysować własnych
  znaczników z Twoich danych (bez płatnej biblioteki Advanced Charts), dlatego użyłem biblioteki, która to umożliwia.
- Revolut X: dokumentacja API wymaga symbolu w ścieżce, więc pary trzeba wylistować w konfiguracji.
- ByBit: pobierane są wykonania (`/v5/execution/list`), które API udostępnia za ostatnie ~2 lata.
- Dockerfile używa obrazu Red Hat UBI (`ubi9/ubi-minimal`) z `registry.access.redhat.com`. Ten sam obraz w `registry.redhat.io`
  wymaga logowania i build w Supervisorze kończy się błędem 401. Proces startuje jako root tylko po to, by poprawić uprawnienia
  zamontowanego `/data`, po czym przełącza się na uid 1001 (`app/main.py::_drop_privileges`), zanim ruszy sieć i synchronizacja.
- Brak kont HA/sekretów w repo; klucze są w opcjach add-onu (typ `password` ukrywa je w UI).
