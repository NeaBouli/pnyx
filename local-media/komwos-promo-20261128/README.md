# KOMWOS Promo Slideshow

Erklaerbild-Slideshow fuer komwos.gr (Kombos Dimokratias).
Fuer die Integration in die Webseite.

## Dateien

- `komwos-erklaervideo.html` — Standalone HTML-Slideshow (3 Szenen, 7s je Szene, griechische Untertitel, Autoplay)
- `scene1-greece-network.png` — Griechenland-Netzwerk-Karte
- `scene2-citizens-collaborating.png` — Buerger arbeiten zusammen
- `scene3-owl-branding.png` — Eulen-Branding mit "KOMWOS Dimokratias" und komwos.gr
- `komwos-voiceover.mp3` — Griechisches Voiceover (Menelaos-Stimme, ~18s)

## Nutzung

Die HTML-Datei ist self-contained und referenziert die Bilder und das Audio relativ.
Zum Testen lokal mit einem HTTP-Server oeffnen:

```bash
cd local-media/komwos-promo-20261128
python3 -m http.server 8080
# -> http://localhost:8080/komwos-erklaervideo.html
```

## Hinweise

- Brand-Name ist immer **KOMWOS** (mit W), nicht KOMVOS
- "Dimokratias" in griechischer Schrift: **Δημοκρατίας**
- Nur "komwos.gr" bleibt in lateinischen Buchstaben
