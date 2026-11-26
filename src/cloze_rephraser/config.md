Use **Tools → Cloze Rephraser…** (or the Config button here) for the settings dialog. The OpenRouter API key is set there; it is stored outside this config and never appears in it.

- `enabled`: rephrase cloze cards during review.
- `model`: OpenRouter model ID. Default `~deepseek/deepseek-flash-latest`.
- `original_on_first_review`: the first time a card is ever shown, show the original text; rephrase from the second showing on.
- `max_alternates`: how many alternate wordings to store per note. One new alternate is generated per review until the note has this many; after that nothing more is generated and one of them is picked at random.
- `prefetch_cards`: how many upcoming cards get an alternate generated ahead of time (default 1).
- `show_original_shortcut`: key that toggles the original text for the current card. Empty disables it.
- `show_original_button`: show a "Base card" button at the bottom left of the review screen, next to Edit, on rephrased cards.
- `show_original_link`: show a small "show original" link under rephrased cards.
- `temperature`: sampling temperature for the model (0 to 1.5).
- `timeout_seconds`: give up on a model call after this long.
- `check_rewording`: after a rewording passes the fixed rules, ask the model once more whether it is grammatical and says the same as the original; a "no" counts as a failed attempt. Doubles the number of calls.
- `vary_math_numbers`: on a card that is a worked calculation, let the model change the numbers (including those in the hidden answers) to a new, consistent instance of the same calculation. A second call recomputes it and rejects it if a number is wrong or the numbers are of a different kind than the original's.
- `max_attempts`: model calls per rewrite when the output fails validation.
- `min_words`: skip fields with fewer words than this around the deletions.
- `max_chars`: skip fields longer than this.
- `reasoning_effort`: sent to OpenRouter as `reasoning.effort`. Empty omits it.
- `api_base`: OpenRouter API base URL.
