# Immagini di Netatmo Enhanced

![Confronto delle tre proposte nei temi chiaro e scuro, con esempi a 16, 24 e 32 pixel e i due loghi orizzontali](anteprima.png)

## Proposte

| Proposta | Segno | Sorgente |
| --- | --- | --- |
| **Quadrante** | Le due frecce sul quadrante del termostato richiamano la sincronizzazione. Il bordo, le frecce e il punto centrale si distinguono anche a 16 px. | [Chiaro](quadrante.svg) · [Scuro](quadrante-dark.svg) |
| Impulso | La traccia del segnale attraversa il display del termostato e termina con una freccia. | [SVG](impulso.svg) |
| Soglia | Il termometro circolare e il segnale radio danno risalto alla misura e alla connettività. | [SVG](soglia.svg) |

Il pacchetto usa **Quadrante**. Il logo orizzontale affianca il nome del progetto al quadrante. La geometria è originale e il nome è composto in Noto Sans, con i caratteri convertiti in tracciati SVG. [Logo chiaro](logo.svg) · [Logo scuro](dark_logo.svg)

| Elemento | Tema chiaro | Tema scuro |
| --- | --- | --- |
| Contorno e testo | `#19324B` | `#EBF4FF` |
| Raffrescamento | `#007984` | `#61D8DD` |
| Riscaldamento | `#BC472D` | `#FF956E` |

## File distribuiti

| Tema | Icona | Logo orizzontale |
| --- | --- | --- |
| Chiaro | `icon.png` · 256 × 256<br>`icon@2x.png` · 512 × 512 | `logo.png` · 1344 × 256<br>`logo@2x.png` · 2688 × 512 |
| Scuro | `dark_icon.png` · 256 × 256<br>`dark_icon@2x.png` · 512 × 512 | `dark_logo.png` · 1344 × 256<br>`dark_logo@2x.png` · 2688 × 512 |

I PNG RGBA sono trasparenti, interlacciati e compressi senza perdita. Il lato corto dei loghi è di 256 px e 512 px. Il contorno raggiunge i bordi delle icone senza margine aggiunto.

Home Assistant 2026.3 e versioni successive caricano le immagini dall’installazione locale in [`custom_components/netatmo_enhanced/brand/`](../../custom_components/netatmo_enhanced/brand). Il Marketplace include questa cartella perché si trova all’interno del componente. Per le integrazioni nel catalogo, le anteprime dipendono dal rilascio disponibile e dall’aggiornamento della cache del catalogo. Una pull request nel repository Brands serve per il flusso delle integrazioni core. [Specifiche delle immagini](https://contributors.home-assistant.io/core/integrations/brands/) · [Guida Marketplace](https://contributors.home-assistant.io/marketplace/guides/integrations/) · [Catalogo Brands](https://github.com/home-assistant/brands#marketplace-icons)

## Esportazione e verifica

I sorgenti del logo contengono una copia dei tracciati del quadrante. Dopo una modifica dell’icona, riportala nei due sorgenti del logo. Esegui questi comandi dalla radice del repository per rigenerare i file con Inkscape e ImageMagick.

```sh
asset_dir=custom_components/netatmo_enhanced/brand
export_dir=$(mktemp -d)
export_asset() {
  inkscape "docs/brand/$1.svg" --export-area-page --export-height="$3" \
    --export-filename="$export_dir/asset.png" &&
  magick "$export_dir/asset.png" -strip -interlace PNG \
    -define png:compression-level=9 "PNG32:$asset_dir/$2.png"
}

export_asset quadrante icon 256
export_asset quadrante icon@2x 512
export_asset quadrante-dark dark_icon 256
export_asset quadrante-dark dark_icon@2x 512
export_asset logo logo 256
export_asset logo logo@2x 512
export_asset dark_logo dark_logo 256
export_asset dark_logo dark_logo@2x 512
```

Controlla dimensioni, canale alfa e interlacciamento con `magick identify -format '%f %wx%h %[channels] %[interlace]\n' "$asset_dir"/*.png`. Confronta i tre segni a 16, 24 e 32 px su sfondo chiaro e scuro. Verifica il logo con entrambi i temi e, dopo l'aggiornamento e il riavvio di Home Assistant, controlla l’icona nella scheda dell’integrazione.
