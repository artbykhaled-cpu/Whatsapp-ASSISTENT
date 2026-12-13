# WhatsApp-Assistent – Anleitung

Der Assistent beantwortet Nachrichten an deine **WhatsApp-Business-Nummer** automatisch mit Claude (KI).
Wenn er etwas nicht sicher weiß, sagt er dem Kunden „Ich melde mich persönlich“ und schickt **dir** eine
WhatsApp-Benachrichtigung.

## Was du brauchst
1. **Eine eigene Telefonnummer für das Geschäft.** Sie darf nicht gleichzeitig in der normalen
   WhatsApp-App aktiv sein (sonst vorher dort löschen).
2. **Ein Meta-Business-Konto** und eine Meta-Entwickler-App (kostenlos).
3. **Ein Anthropic-Konto** mit API-Schlüssel (console.anthropic.com). Es fallen Kosten pro Nachricht an.
4. **Einen Server, der rund um die Uhr läuft**, z. B. Render.com, Railway.app oder einen kleinen VPS.

## Schritt 1 – Geschäftsinfos eintragen
Öffne `geschaeftsinfo.md` und trag Preise, Leistungen, Lieferzeiten und häufige Fragen ein.
Der Assistent weiß **nur**, was dort steht.

## Schritt 2 – WhatsApp Business API einrichten
1. Gehe zu developers.facebook.com → **Meine Apps** → **App erstellen** → Typ **Business**.
2. Füge das Produkt **WhatsApp** hinzu und verbinde deine Geschäftsnummer.
3. Notiere dir:
   - **Telefonnummer-ID** → `WHATSAPP_PHONE_NUMBER_ID`
   - **App-Geheimschlüssel** (App-Einstellungen → Allgemein) → `WHATSAPP_APP_SECRET`
4. Erstelle ein **dauerhaftes Zugriffstoken**: Business-Einstellungen → Systemnutzer → Token generieren
   (Berechtigungen `whatsapp_business_messaging` und `whatsapp_business_management`) → `WHATSAPP_TOKEN`.

## Schritt 3 – Konfiguration
Kopiere `.env.example` zu `.env` und trag alle Werte ein. Bei Render/Railway trägst du sie stattdessen
als „Environment Variables“ im Dashboard ein.

## Schritt 4 – Starten
Lokal zum Testen:
```bash
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```
Auf Render/Railway: als **Startbefehl** `uvicorn app:app --host 0.0.0.0 --port $PORT` eintragen.

## Schritt 5 – Webhook bei Meta eintragen
In deiner Meta-App → WhatsApp → **Konfiguration** → Webhook:
- **Callback-URL:** `https://DEINE-SERVER-ADRESSE/webhook`
- **Verify-Token:** dasselbe Wort wie `WHATSAPP_VERIFY_TOKEN`
- Danach beim Feld **messages** auf „Abonnieren“ klicken.

Fertig! Schreib deiner Geschäftsnummer zum Test eine Nachricht.

## Selbst übernehmen
Schreib von deiner privaten Nummer (`OWNER_WHATSAPP_NUMBER`) an die Geschäftsnummer:
- `stop 4917612345678` → Der Assistent antwortet diesem Kunden nicht mehr, du übernimmst.
- `start 4917612345678` → Der Assistent antwortet wieder.

Um selbst zu antworten, nutzt du z. B. die **Meta Business Suite**.

## Gut zu wissen
- Der Assistent liest nur **Text**. Bei Bildern oder Sprachnachrichten bittet er um Text und benachrichtigt dich.
- Der Gesprächsverlauf wird in `verlauf.db` gespeichert. Das sind Kundendaten, also sicher aufbewahren
  (Datenschutz/DSGVO: ggf. in deiner Datenschutzerklärung erwähnen).
- Kosten sparen: In `.env` `CLAUDE_MODEL=claude-sonnet-5-5` eintragen. Das ist günstiger, die Antworten
  sind etwas einfacher.
- Der Assistent gibt sich nicht als Mensch aus. Fragt jemand, sagt er ehrlich, dass er ein digitaler Assistent ist.
