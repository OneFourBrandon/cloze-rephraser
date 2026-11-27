# Cloze Rephraser

An Anki add-on that rewords cloze cards at review time, so you have to recall the fact instead of recognising a sentence you have memorised.

Note in Anki:

> `{{c1::Insulin::hormone}} is secreted by the {{c2::beta cells}} of the pancreas.`

What you might see when card 1 comes up:

> When the pancreas releases **[hormone]**, the beta cells are the source.

The hidden answer, its cloze number and its hint are the same as in the note. Only the sentence around them changes, and the back of the card shows the same reworded sentence with the answer revealed.

Your notes are never modified. Every alternate wording is generated from the note's own text (the base), never from another alternate, so wordings cannot drift away from what you wrote.

## Install

Needs Anki 25.02 or newer, on Windows, macOS or Linux.

1. Download `cloze_rephraser.ankiaddon` from the [latest release](https://github.com/OneFourBrandon/cloze-rephraser/releases/latest).
2. In Anki, open **Tools → Add-ons → Install from file…** and pick the downloaded file.
3. Restart Anki.
4. Set your OpenRouter key as described in the next section. Until then the add-on does nothing.

To update, install the newer file the same way. Your key, settings and stored wordings are kept.

To build the file yourself instead, clone this repository and run `python tools/build.py`; it writes `dist/cloze_rephraser.ankiaddon`. You can also copy the folder `src/cloze_rephraser` into Anki's add-ons folder (**Tools → Add-ons → View Files** shows where it is) and restart Anki.

The add-on is independent of Anki Explainer and does not need it.

## Set the API key

1. Get an OpenRouter key at <https://openrouter.ai/keys>.
2. In Anki: **Tools → Cloze Rephraser…** (or Add-ons → Cloze Rephraser → Config).
3. Paste the key into **OpenRouter API key** and press OK. **Test connection** checks it first if you like.

The key is stored the way Anki Explainer stores its key: in the OS keyring when Anki's Python has the `keyring` package, otherwise in `user_files/secret.json` inside the add-on folder. It is never written to the add-on config (`meta.json`). After saving, the dialog only shows the last four characters. Leaving the field empty keeps the saved key.

Until a key is set the add-on does nothing and cards look as usual.

## Settings

In the dialog:

| Setting | Default | Meaning |
| --- | --- | --- |
| Rephrase cloze cards during review | on | Master switch. |
| OpenRouter API key | none | See above. |
| Model ID | `~deepseek/deepseek-flash-latest` | Any OpenRouter model ID. This is the same model Anki Explainer uses by default. |
| Show the original the first time a card is seen | on | A card you have never reviewed shows the note's own text. Rephrasing starts at its second showing. |
| Check each rewording for grammar and meaning | on | A second call that rejects rewordings that read wrongly or change the meaning. |
| Give calculation cards new numbers | on | See "Calculation cards get new numbers" below. |
| Alternates stored per note | 5 | How many different wordings to keep per note. See the policy below. |
| Cards prepared ahead | 1 | How many upcoming cards get a wording generated before you reach them. |
| Show original text shortcut | `Alt+O` | Toggles between the reworded and the original card. |
| Show a "Base card" button | on | A button at the bottom left of the review screen, next to Edit. It appears on rephrased cards and switches between the rephrased and the original card. |
| Show a small "show original" link | on | The same toggle as a faint link under the card. |
| Delete stored alternates | | Empties the store; wordings are generated afresh. |

More options are in the add-on's JSON config (Add-ons → Cloze Rephraser → Config is replaced by the dialog, so edit `meta.json` or use the defaults): `temperature` (0.7), `timeout_seconds` (20), `max_attempts` (3), `min_words` (3), `max_chars` (3000), `reasoning_effort` (`none`), `api_base`.

## When wordings are generated and which one you see

- **Base card.** The note is the base and stays as it is. The model is always given the base text to rewrite. Every alternate already stored for the note is listed in the prompt as wording to avoid, and a result that reads the same as a stored one (ignoring case, spacing and punctuation) is rejected and retried rather than stored twice.
- **First showing.** A card that has never been reviewed (a new card) is shown with the original text, so you learn the fact from the base wording. While it is on screen its first alternate is generated, ready for the second showing. Cards you had already reviewed before installing the add-on are rephrased straight away.
- **One card ahead.** While you look at a card, the add-on makes sure the card on screen and the next card in the queue each have an unseen alternate stored. The call runs on a background thread, so by the time you answer, the next card's wording is normally ready. Opening a deck's overview screen starts this for the first card.
- **Filling up.** A note gets one new alternate per review until it has *Alternates stored per note* of them. The next alternate is generated while the current one is on screen, so while the list is still filling each review shows a wording you have not seen.
- **Full.** Once a note has that many, no more model calls are made for it. Each review picks one of the stored alternates at random, never the one shown at the previous review (unless there is only one).
- **Not ready in time.** If no unseen alternate is ready when the card comes up, you get a stored one you have seen before, and if there is none yet, the original card. The card on screen is never swapped mid-review, so front and back always match.
- **Edited notes.** Alternates are tied to the exact field text. Edit the note and its alternates are discarded and regenerated from the new text.
- **Deleted notes.** Each time a profile opens, the stored alternates are checked against the collection, and those of notes that no longer exist are deleted. This also catches notes deleted on another device and removed here by sync.
- **Siblings.** Alternates belong to the note, so the cards of one note (c1, c2, …) share them.

Alternates are kept in `user_files/cache.sqlite3` and survive restarts. Cost is at most *Alternates stored per note* accepted rewordings per note, ever (two calls each with the check on).

## What is rephrased and what is left alone

A card is handled when its note type is a cloze type (`type == MODEL_CLOZE`) or its template uses a `{{cloze:…}}` filter, and the field contains `{{c1::…}}` markup. Note type names are not looked at, so Cloze, Cloze+, AnkiGPT Cloze, Cloze-MileDown, RPAS Cloze and similar all work.

Before the text goes to the model, everything that must not change is replaced by a locked token: each cloze deletion (with anything nested inside it), MathJax (`\( \)`, `\[ \]`), `[latex]`, `[sound:…]`, images, tables and scripts. Ordinary HTML tags stay in place. The model's answer is accepted only if:

- every token comes back exactly once and unedited;
- after putting the markup back, Anki-style parsing finds the same deletions: same numbers, same hidden text, same hints;
- the same HTML tags are present and still nest properly, and no stray `<` or `>` appeared;
- no MathJax, media or cloze markup was added;
- the hidden answer does not appear in the surrounding sentence more often than before;
- the length is in a sane range and the text actually changed.

Those rules cannot judge grammar or meaning, so a rewording that passes them is sent to the model once more, next to the original, with the question whether it is grammatical and says the same thing. A "no" discards it and the model tries again. This doubles the number of calls; *Check each rewording for grammar and meaning* in the settings turns it off.

Anki's own parser is asked for a second opinion (same cloze numbers) before the card is rendered.

Left as they are:

- Image Occlusion notes.
- Fields with no sentence around the deletion (fewer than `min_words` words outside the deletions, such as `{{c1::chien}}: dog`).
- Fields longer than `max_chars`, and fields with an unclosed `{{c1::`.
- Everything outside the reviewer: browser, previewer, card layout, exports, sync.

On `{{type:cloze:…}}` cards, alternates that would change the order of deletions sharing a number are not used, because Anki checks typed answers in note order.

## Calculation cards get new numbers

A card that is a worked calculation, such as

> `With n = 16 items and p = 4 processes, each process gets {{c1::4}} items.`

would be easy to answer from memory however the sentence is worded. For these, the model may write a new instance of the same calculation instead ("With n = 24 items and p = 3 processes, each process gets **8** items"). This is the only case in which the hidden answer shown differs from the one in your note. The note itself is still never changed, and the Base card button shows it.

- The model marks such an output with a first line `math-problem: true`. Only then may numbers inside locked tokens differ, and nothing but numbers: the words, symbols and format inside each deletion must stay as they are.
- Fixed rules reject a new version whose numbers have more decimal places than the original's or are much larger, or in which no number changed.
- A second call then works the new numbers through and rejects the version if any stated number is wrong, the kind of problem changed, or a result became trivial. Without an "OK" from this check the version is not stored.
- Numbers that are facts (dates, constants, sizes fixed by a definition, numbers in code) are left alone; those cards are reworded as usual.
- Cards with a type-in-the-answer box never get new numbers, because Anki compares what you type with the note's own answer.

*Give calculation cards new numbers* in the settings turns this off.

## Failures

If the call fails, times out, or the output fails validation or the check (three attempts in all), the original card is shown. Nothing is displayed and review is never blocked. A note that failed is not retried for 10 minutes. A rejected key, missing credits or an unknown model pauses all calls for 5 minutes. The settings dialog shows counts for the session and the last problem.

## Privacy

The text of cloze fields in cards you are about to review is sent to OpenRouter and the model provider you chose. Nothing else is sent.

## Development

```
python -m unittest discover -s tests -t .
```

runs the unit tests (cloze parsing, masking, validation, alternates policy, client, key store). Run it with Anki's Python to include the tests that render through the real Anki backend:

```
%LOCALAPPDATA%\AnkiProgramFiles\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

`python tools/e2e/run.py [collection.anki2]` runs an end-to-end test in a real Anki: it builds a throwaway base folder in `./e2e_run`, starts a fake OpenRouter on localhost, opens a second Anki window on that folder, reviews a test deck with several cloze note types and checks what was on screen. It does not touch `%APPDATA%\Anki2` or an Anki that is already open.

`python tools/try_model.py` sends sample fields to the real model and prints the accepted alternates and any rejections.

Layout: `src/cloze_rephraser/cloze.py` (parsing, masking, validation), `prompt.py`, `openrouter.py`, `engine.py` (background generation), `cache.py` (alternates store and selection), `secrets.py`, `addon.py` (Anki hooks and display-only rendering), `settings_dialog.py`.
