# Romanian term table

The approved Romanian renderings for every glossary term that appears in the
interface, plus the interface vocabulary that names actions and sections. This
file is the translation contract: the Romanian catalogue uses these renderings, and
the copy policy test rejects the avoided forms.

`GLOSSARY.md` remains the canonical English vocabulary. This table is its Romanian
projection, not a second glossary; if a rendering here conflicts with a glossary
definition, the definition wins and this table changes.

## Core terms

| English | Romanian | Notes |
|---|---|---|
| A/B | **A/B** | Literal feature name. Never **A-B**. |
| Artifact | **rezultat** | Never **artefact**, which in Romanian also names a spurious signal or defect. |
| Batch export | **export în lot** | The UI action is **Exportă toate rezultatele**; never **export masiv**. |
| Cache | **cache** | Kept. Write **cache-ul** with the hyphen. |
| Corresponding source | **Sursa corespunzătoare** | The GPL term. |
| Degraded mode | **mod degradat** | Only if a degraded capability is announced in the UI. |
| Diagnostics report | **diagnostic** | Singular. The report body stays English. |
| Export | **export** | Noun **export**, verb **Exportă**. |
| Export filename template | **Șablon nume fișier export** | The one persisted preference naming Export files. Never **convenție de denumire**, **presetare nume fișier**, **model de denumire**, or **schemă nume fișier**. |
| Import | **import** | Noun **import**, verb **Importă**. Never **încarcă**, **adaugă**, or **ingerează**. |
| Instrumental | **instrumental** | Kept. An Instrumental is not a Stem. |
| Interface language | **limba interfeței** | The setting label is **Limbă**. |
| Job | **sarcină** | UI only. Logs and the diagnostics report keep **job**. |
| Keyboard shortcut | **scurtătură de tastatură** | One key press that runs a control's action; never **hotkey**, **keybinding**, **key binding**, or **accelerator**. |
| Local file | **fișier local** | A Source origin, not a Track. |
| Loop | **buclă** | Playback mode that repeats a Section; never **repetare**, **ciclu**, or **A-B**. |
| Master | **master** | The Render set's master row; the pair badges carry Pitch and Speed. |
| Mixdown | **Mixdown** | An Export of one Output version's Stems under the Mixer state. Never **mix**, **mixaj**, **bounce**, **custom mix**, or **render mix**. |
| Mixer | **Mixer** | The per-Stem controls over Preview and a Mixdown. Never **mixaj**, **volum**, or **fader**. |
| Mixer gain | **câștig Mixer** | Applied to Preview and a Mixdown, per Stem, in dB; never **volum** or **fader**. **Nivel** names the Artifact set's presentation gain, not a Mixer gain. |
| Native file | **fișier importat** | The UI calls it the Imported file; never **fișier brut** or **fișier sursă**. |
| Original | **original** | The unshifted master in Outputs and A/B. Not the Native file. |
| Output | **rezultat** | One playable row in the Outputs card; the card is **Rezultate**. Never **piesă** or **canal**. |
| Outputs | **Rezultate** | The Outputs card. |
| Output version | **versiunea rezultatului** | The selection shown by the Outputs version tabs. Never **tab de rezultat** or **grup de rezultate**. |
| Partial | **parțial** | Only if a partial file is named. |
| Pitch shift | **transpunere** | The Pitch & Speed card is **Transpunere și viteză**; the engine is **motor de transpunere**. |
| Playback | **redare** | |
| Preview | **previzualizare** | |
| Recent | **recente** | |
| Render | **randare** | Verb **a randa**, button **Randează**. |
| Render set | **set de randare** | The Outputs version one Render produces. Already used in the Separation replacement dialog. |
| Restore | **restabilire** | The one-time offer to reopen the Tracks most recently open from the cache. The action is **Restabilește**; the list is **Lista de restabilire**. Never **sesiune**, **proiect**, **bibliotecă**, or **fișiere recente** when Restore is meant. |
| Save original | **Salvează fișierul importat…** | Translated by its object, never **Salvează originalul**, which collides with Original. |
| Section | **secțiune** | An in/out pair inside one Output version. Never **selecție**, **regiune**, **decupare**, **interval**, or **marker**. |
| Section export | **export secțiune** | Never **export decupat**, **export regiune**, or **export interval**. |
| Selected Stem | **Stem-ul selectat** | The one Mixer row the M/S shortcuts act on. Never **Stem focusat**, **Stem activ**, or **focused Stem**. |
| Semitone | **semiton** | Plural **seminotonuri**. |
| Separation | **separare** | Verb **Separă**. |
| Separation model | **model de separare** | Chosen per Separation and recorded with it. The user labels are **Standard**, **Fine-tuned**, and **Șase stemuri**; the technical name (`htdemucs`, `htdemucs_ft`, `htdemucs_6s`) is secondary text. Never **motor**, **algoritm**, or **separator**. |
| Source | **sursă** | A Track's origin or the signal-path input. |
| Speed | **viteză** | The control is **Viteză**; the card is **Transpunere și viteză**. Never **tempo** or **viteză de redare**. |
| Stem | **stem** | Kept. Plural **stemuri**. Never **pistă**. |
| Track | **piesă** | A single audio item. Never **pistă**; **pistă audio** is an audio stream, not a Track. |
| Workspace | **spațiu de lucru** | Only if the session collection is named in the UI. |

## Stem roles

| English | Romanian |
|---|---|
| Vocals | **Voci** |
| Instrumental | **Instrumental** |
| Drums | **Tobe** |
| Bass | **Bas** |
| Guitar | **Chitară** |
| Piano | **Pian** |
| Other | **Altele** |

## Interface vocabulary

| English | Romanian |
|---|---|
| About | **Despre** |
| All outputs in this version | **Toate rezultatele din această versiune** |
| App | **Aplicație** |
| Behaviour | **Comportament** |
| Bundled versions | **Versiuni incluse** |
| Cancel | **Anulează** |
| Choose another folder… | **Alege alt folder…** |
| Choose folder… | **Alege folderul…** |
| Clear cached audio | **Golește cache-ul audio** |
| Clear recent files | **Șterge fișierele recente** |
| Clear Section | **Șterge secțiunea** |
| Clear YouTube cache | **Golește cache-ul YouTube** |
| Close | **Închide** |
| Copy diagnostics | **Copiază diagnosticul** |
| Clipping | **Saturație** |
| Details | **Detalii** |
| Dismiss | **Închide** |
| Drop audio files here | **Trage fișiere audio aici** |
| Export | **Exportă** |
| Export all outputs | **Exportă toate rezultatele** |
| File name | **Nume fișier** |
| Fine-tuned | **Fine-tuned** | The model label; kept as the product names it. |
| Format | **Format** |
| Gain | **Câștig** |
| Import a track | **Importă o piesă** |
| Import audio | **Importă audio** |
| In (Section) | **Început** |
| Language | **Limbă** |
| Length | **Durată** |
| Licence | **Licență** |
| Licence files | **Fișiere de licență** |
| Mute | **Mut** |
| Open licences folder | **Deschide folderul de licențe** |
| Open log | **Deschide jurnalul** |
| Open log folder | **Deschide folderul jurnalelor** |
| Out (Section) | **Sfârșit** |
| Outputs | **Rezultate** |
| Playlist | **listă de redare** |
| Preview unavailable | **Previzualizare indisponibilă** |
| Primary | **principal** |
| Recent files cleared | **Fișierele recente au fost șterse.** |
| Remove | **Elimină** |
| Render | **Randează** |
| Reset | **Resetează** |
| Retry | **Reîncearcă** |
| Separation model | **Model de separare** |
| Settings | **Setări** |
| Show all | **Arată tot** |
| Show less | **Arată mai puțin** |
| Solo | **Solo** |
| Storage | **Stocare** |
| Sum | **sumă** |
| Six stems | **Șase stemuri** |
| Standard | **Standard** |
| Support | **Asistență** |
| System | **Sistem** |
| Third-party notices | **Licențe terțe** |
| This output | **Acest rezultat** |
| Updating | **Se actualizează** |
| Version | **Versiune** |
| View | **Vezi** |
| Worker process | **proces separat** |

The YouTube error copy says **listă de redare**, not the English loanword
**playlist**. The separation worker is **procesul separat**, never
**procesul de lucru**. A size written out uses **octeți**; the symbols `MB` and
`GB` stay invariant.

## Job labels

| English | Romanian |
|---|---|
| Importing | **Se importă** |
| Separating | **Se separă** |
| Rendering | **Se randează** |
| Exporting | **Se exportă** |
| Saving original | **Se salvează fișierul importat** |
| Downloading model | **Se descarcă modelul** |
| Starting | **Se pornește** |
| Working | **Se lucrează** |

## Plurals

Romanian uses three CLDR forms: **one** for 1, **few** for 0, 2–19, and the
hundreds that end in 01–19 (`101–119`, `201–219`, …), and **other** for
everything else. The **other** form takes **de** before the noun.

| Count | Form | Example |
|---:|---|---|
| 1 | one | `1 fișier`, `1 stem`, `1 minut` |
| 0, 2–19, 101–119, 201–219, … | few | `2 fișiere`, `19 stemuri`, `101 stemuri` |
| 20–100, 120–199, … | other | `20 de fișiere`, `120 de stemuri`, `20 de minute` |

The English catalogue uses **one** and **other** only. A plural entry is an object
with the locale's forms, not a set of singular/plural constants.

## Diacritics and punctuation

Use comma-below **ș** (U+0219) and **ț** (U+021B), never the cedilla forms
**ş** and **ţ**. Use **ă**, **â**, and **î** normally. Romanian quotation marks
are **„…“**. Technical units and symbols keep their invariant form: `MB`, `GB`,
`kHz`, `dB`, `44.1`, `m:ss`, `+3`, `−3`.

## Stays English

Product and vendor names (**StemForge**, **yt-dlp**, **yt-dlp-ejs**, **Deno**,
**Demucs**, **htdemucs**, **Rubber Band**, **FFmpeg**, **WebKitGTK**, **GTK**,
**GStreamer**, **WebView2**, **YouTube**); audio formats and technical units
(**WAV**, **FLAC**, **MP3**, **M4A**, **CPU**, **glibc**); command lines and
environment variables; log and diagnostics text; exported filenames and audio
tags; licence documents and their file names.

## Avoided renderings

The copy policy may test for these forms in the Romanian catalogue:

- **pistă** for a Track or Stem; only **pistă audio** for an audio stream.
- **încarcă**, **adaugă**, **ingerează** for Import.
- **artefact** for an Artifact.
- **export masiv** for a Batch export.
- **Salvează originalul** for Save original.
- **job** in the interface for a Job.
- **fișier brut** or **fișier sursă** for a Native file.
- **motor**, **algoritm**, or **separator** for a Separation model.
- **volum** for a Mixer gain.
- **fader** for the Mixer or a Mixer gain.
- **mix** or **mixaj** for the Mixer or a temporary mix.
- **selecție**, **regiune**, **decupare**, **interval**, or **marker** for a Section; the English
  equivalents are **trim**, **selection**, **region**, **clip**, **range**, and **marker**.
- **repetare**, **ciclu**, or **A-B** for Loop; the English equivalents are **repeat mode**,
  **cycle**, and **A-B repeat**.
- **export decupat**, **export regiune**, or **export interval** for Section export; the English
  equivalents are **trimmed export**, **region export**, **range export**, and **clip export**.
- **A-B** for the A/B feature; the literal name is **A/B**.
- **piesă** or **canal** for an Output; **piesă** names a Track.
- **focused Stem**, **Stem focusat**, or **Stem activ** for the Selected Stem; "focused"
  already means keyboard focus.
- **accelerator** for a Keyboard shortcut; the UI term is **scurtătură de tastatură**.
- **sesiune**, **proiect**, **bibliotecă**, or **fișiere recente** for Restore; the English
  equivalents are **session**, **project**, **library**, and **Recent files** when Restore
  is meant.
- **convenție de denumire**, **presetare nume fișier**, **model de denumire**, or
  **schemă nume fișier** for the Export filename template; the English equivalents are
  **naming convention**, **filename preset**, **naming pattern**, and **filename scheme**.
