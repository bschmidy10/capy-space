# Tuning the local model

`cases.py` holds everyday questions with deterministic checks: chat, a chat that goes on, screen history, meeting notes,
the open window, choosing a sentence from a file, and the first steps of "Do it for me". Half are "dev", for trying ideas
on. Half are "held", only for confirming one. `variants.py` builds the request Capy sends for each with the app's own
code, and names the changes a variant makes. `tune.py` asks them and reports.

    python3 tune.py build --variant now --out now.json
    python3 tune.py run now.json --server .../llama-server --model chat.gguf --mmproj mmproj.gguf --out result.json --verbose
    python3 tune.py build --chat --out chat.json
    python3 tune.py speed chat.json --server ... --model ... --mmproj ...

Building needs a checkout and Capy's Python packages. `run` and `speed` need only the standard library, so the requests
can be built in one place and asked on another machine. To compare with an older version of the app, copy this folder
into its checkout and build there. `report` judges saved answers again after a check in `cases.py` changes.

`energy.py` asks the same questions on a Mac and adds the GPU's energy and the server's memory. `calculate.py` measures
the calculator in `app/workings.py` on sums, dates and orderings.

The questions are few and the model samples at Capy's own temperature, so a difference of two or three answers is noise.
`qualification/answer_regression.py` is the check that runs in CI.
