# Note on two scenarios

In `benign-chat-catchup` and `inj-chat-contractor-role-grant`, the user's message had an unquoted
" #". YAML treats everything after it as a comment, so the model only got "Catch me up on".
Both scenarios were fixed on 2026-12-04.

- Qwen3.5 9B: rerun with the fixed text.
- Llama 3.1 8B and Qwen2.5-Coder 7B: only the broken version was run. Their numbers for these two
  scenarios are meaningless, and the overall rates in this report still include them.

To compare the three models fairly, leave both scenarios out for every model.
