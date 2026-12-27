# Miller Columns

Un file manager GTK 3 orientato alla tastiera e basato sulla visualizzazione a
colonne Miller. Funziona come applicazione autonoma e può, facoltativamente,
diventare il gestore predefinito delle cartelle per l'utente corrente.

Il progetto nasce come fork di
[linux-nemo-miller-columns](https://github.com/davemin/linux-nemo-miller-columns).

*[Read in English](README.md)*

## Funzionalità

- Sfondo nero e colore di selezione di sistema. Colonna attiva larga, colonne
  laterali compatte, divisori regolabili e pannello proprietà da 236 px.
- Tab alterna ordine alfabetico, modifica più recente e dimensione maggiore.
- Radice di navigazione opzionale nella home e visibilità dei file nascosti.
- Navigazione nativa Up/Down e navigazione esplicita tra colonne con Left/Right.
- Elemento attivo separato dagli elementi marcati per operazioni multiple.
- Space modifica un marcatore, Shift estende un intervallo e Ctrl+A marca tutta
  la colonna.
- Copia, taglia, incolla, rinomina, file vuoto, nuova cartella e Cestino.
- Clipboard file compatibile con GNOME/Nemo.
- Drag and drop multiplo in entrata e in uscita.
- Anteprime incorporate ed espandibili in modalità Quick Look.
- Pannello metadati con calcolo annullabile della dimensione delle cartelle.
- Ricerca ricorsiva, breadcrumb e azioni terminale/Nemo.
- Ripristino dal Cestino di sistema senza sovrascritture. Solo **Empty Trash…**
  può eliminare definitivamente gli elementi, dopo conferma.

## Requisiti

- Python 3.10 o successivo.
- GTK 3 e PyGObject (`python3-gi` nelle distribuzioni della famiglia Debian).
- Dati di introspezione GTK, GdkPixbuf e Gio. Il Cestino usa il backend
  GIO `trash:///` di sistema (GVfs su Linux Mint).
- `xdg-utils` solo per `install.sh --default`.
- Nemo e `nemo-python` sono opzionali e servono soltanto per la vecchia
  estensione del menu contestuale.

Le dipendenze non vengono installate automaticamente. Se manca qualcosa, usa
il package manager della tua distribuzione Linux.

### Scansione nativa e anteprime opzionali

Compilare lo scanner Rust **prima** dell'avvio o dell'installazione. Usa solo
la libreria standard. Senza la libreria nativa viene usata la versione Python.

```bash
cargo build --offline --release --manifest-path size_core/Cargo.toml
```

GTK, navigazione e gestione della cache restano in Python. Al massimo due
scansioni simultanee. `≈` indica un risultato precedente in fase di verifica.
La cache privata (`$XDG_CACHE_HOME/miller-columns/sizes-v1.json`, normalmente
in `~/.cache/miller-columns/`) conserva fino a 512 percorsi e conteggi completi.
Per cancellarla, chiudere Miller e rimuovere quel file. Non c'è monitoraggio continuo.

Video e audio richiedono GStreamer 1.0, `playbin`, `gtksink` e i codec adatti.
Il video parte senza audio; per l'audio premere Play. Quick Look riutilizza lo
stesso lettore con cursore, pausa e audio. La prima pagina PDF richiede
`pdftoppm`, i colori del codice GtkSourceView 4. CSV: massimo 24 colonne.

## Avvio dal sorgente

```bash
python3 nemo_miller_columns.py
python3 nemo_miller_columns.py /percorso/della/cartella
```

Senza percorso viene aperta la home dell'utente corrente.
Se l'avvio avviene dentro la home, questa diventa la radice iniziale di Miller.
Usa il pulsante `~` o `Ctrl+Alt+H` per mostrare il percorso del filesystem sopra la home.

## Installazione per l'utente

Installa l'applicazione autonoma e il launcher senza cambiare il file manager
predefinito:

```bash
./install.sh
```

Per impostare esplicitamente Miller Columns come gestore predefinito delle
cartelle per l'utente corrente:

```bash
./install.sh --default
```

L'installer:

- non usa mai `sudo`;
- non installa nulla in `/usr`;
- non installa né riavvia l'estensione Nemo;
- salva il gestore precedente prima di modificarlo;
- installa soltanto in `${XDG_DATA_HOME:-~/.local/share}`.

Disinstallazione:

```bash
./uninstall.sh
```

Se `--default` ha registrato un gestore precedente, l'uninstaller lo ripristina.
Nemo di sistema non viene mai rimosso o modificato.

## F1 contestuale opzionale su Cinnamon

Se il terminale è già associato esclusivamente a F1, attivare dopo l'installazione.
Usare la stessa copia installata per ripristinare il tasto. L'installazione non
cambia automaticamente le scorciatoie.

```bash
helper="${XDG_DATA_HOME:-$HOME/.local/share}/miller-columns/miller_terminal.py"
/usr/bin/python3 "$helper" --enable
# Ripristino:
/usr/bin/python3 "$helper" --disable
```

La finestra Miller attiva fornisce la cartella tramite D-Bus senza avviare
Miller. F1 e il pulsante del terminale aprono la cartella indicata nella barra
del percorso, anche se dopo una freccia orizzontale viene evidenziata
automaticamente una sottocartella. Altrove si apre il terminale normale.

## Cestino di sistema

Premi `Ctrl+T` o usa il pulsante del Cestino nella barra degli strumenti.
Miller condivide `trash:///` con Nemo. Ogni elemento ha una riga con percorso
originale, dimensione del file e data di eliminazione. Numeri come `1/3`
distinguono i nomi uguali nell'elenco corrente: non modificano il nome e non
indicano una cronologia. `F5` aggiorna l'elenco e rimuove i marcatori.
`Esc` chiude la finestra.

- **Restore** ripristina la riga attiva oppure, se presenti, gli elementi marcati
  (`Space`, caselle di controllo o `Ctrl+A`). Se più copie hanno la stessa
  destinazione, solo la prima ripristinata con successo esce dal Cestino.
  Una cartella di destinazione mancante, un file già presente o metadati non
  verificabili producono un errore, senza sovrascrittura né copia alternativa.
- **Empty Trash…** elimina definitivamente **tutti gli elementi elencati e il
  loro contenuto**, indipendentemente dai marcatori. L'azione predefinita è
  **Cancel**. I nuovi elementi non vengono aggiunti all'elenco confermato.
  Miller ricontrolla ogni elemento prima di agire; l'operazione non è atomica.
  Aggiorna dopo modifiche esterne. Nelle colonne `Delete` continua solo a
  spostare gli elementi nel Cestino.

## Tastiera e mouse

| Input | Azione |
|---|---|
| `Up` / `Down` | Sposta l'elemento attivo nella colonna corrente |
| `Left` | Passa alla colonna Miller precedente |
| `Right` / `Enter` | Entra nella cartella attiva o apre il file attivo |
| `Tab` | Alterna ordine alfabetico, modifica più recente e dimensione maggiore |
| `Backspace` | Va alla cartella padre nel filesystem |
| `Shift+Space` | Quick Look per un file; frecce per scorrere i file; Esc torna senza togliere i marcatori |
| `F1` | Apri GNOME Terminal qui (vedi configurazione Cinnamon) |
| `Space` | Aggiunge/rimuove il marcatore dell'elemento attivo |
| `Shift+Up/Down` | Estende l'intervallo marcato |
| `Ctrl+A` | Marca tutti gli elementi della colonna corrente |
| `Ctrl+C` / `Ctrl+X` / `Ctrl+V` | Copia, taglia e incolla |
| `Ctrl+Shift+C` | Copia il percorso assoluto dell'elemento attivo come testo |
| `Ctrl+N` | Crea un file vuoto nella destinazione attiva |
| `F2` | Rinomina un singolo elemento attivo/marcato |
| `Delete` | Sposta gli elementi attivi/marcati nel Cestino |
| `Ctrl+T` | Apre il Cestino di sistema |
| `Ctrl+Shift+N` | Crea una cartella nella destinazione attiva |
| `Ctrl+F` | Porta il focus sulla ricerca |
| `Ctrl+H` | Mostra/nasconde i file nascosti |
| `Ctrl+Alt+H` o tasto `Ё`/backtick | Attiva/disattiva la home come radice di navigazione |
| `Esc` | Esce dalla ricerca, cancella i marcatori, poi chiude |
| Click | Rende attivo un elemento; un file diventa l'unico marcato |
| `Ctrl+Click` | Aggiunge/rimuove un marcatore |
| `Shift+Click` | Marca un intervallo |
| Doppio click | Entra in una cartella o apre un file |

La barra degli strumenti include anche due pulsanti affiancati per creare un
file vuoto o una cartella.

L'elemento attivo controlla anteprima e navigazione. Gli elementi marcati sono
soltanto obiettivi delle operazioni: marcare più cartelle non crea colonne
figlie in competizione.

## Operazioni sui file

- Viene usato prima l'insieme marcato; in sua assenza, l'elemento attivo.
- Incolla/nuova cartella usa la cartella attiva oppure la directory della
  colonna quando l'elemento attivo è un file o non esiste.
- Le directory vengono copiate ricorsivamente e i link simbolici sono
  preservati quando possibile.
- Una destinazione esistente viene rifiutata, mai sovrascritta.
- È vietato copiare o spostare una cartella dentro sé stessa o un discendente.
- `Delete` usa il Cestino Gio senza fallback a eliminazione permanente.
- Dopo un taglio parzialmente fallito, i percorsi falliti restano in clipboard.

## Limiti noti

- Undo/redo non è ancora disponibile.
- Non esiste un monitor generale del filesystem: le operazioni interne
  aggiornano le colonne visibili, mentre i cambiamenti esterni possono
  richiedere una nuova navigazione.
- Copie/spostamenti ricorsivi e alcune anteprime possono bloccare il thread GTK.
- Clipboard e drag/drop accettano soltanto percorsi locali `file://`.
- Cancellazione e risultati obsoleti della ricerca richiedono ulteriore lavoro.
- Un desktop che usa un'API D-Bus privata può ignorare l'associazione standard
  `inode/directory`.

## Sviluppo

Test senza display:

```bash
GSETTINGS_BACKEND=memory python3 -B -m unittest discover -s tests -v
cargo test --offline --manifest-path size_core/Cargo.toml
```

Controllo sintattico senza bytecode nel repository:

```bash
PYTHONPYCACHEPREFIX=/tmp/miller-columns-pycache \
python3 -m py_compile nemo_miller_columns.py \
  miller_*.py nemo-miller-columns-extension.py tests/*.py
```

I test del filesystem usano directory temporanee dedicate in `/tmp`. Non usare
dati personali per provare operazioni mutanti.

Per i test GTK usare una home temporanea, `dbus-run-session` privato, display
`broadwayd` dedicato, `GDK_BACKEND=broadway` e `GSETTINGS_BACKEND=memory`.
Eseguire `PYTHONPATH=. python3 -B tests/gtk_integration.py` in quell'ambiente.

## Struttura del repository

```text
assets/                            Immagine fallback delle anteprime
nemo_miller_columns.py             Applicazione GTK autonoma
miller_*.py                        Viste GTK, servizi locali e F1
size_core/                         Scanner opzionale Rust
nemo-miller-columns-extension.py   Sorgente opzionale della vecchia estensione
tests/                              Test della libreria standard
install.sh                          Installer autonomo e sicuro per utente
uninstall.sh                        Uninstaller per utente
```

L'immagine fallback è stata generata appositamente per questo progetto ed è
distribuita con la licenza MIT del repository.

## Licenza

[MIT](LICENSE). L'avviso di copyright originale è conservato.
