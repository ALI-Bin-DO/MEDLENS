# MedLens: How Large Must a Local Model Be?

Code, results and analysis for the paper *How Large Must a Local Model Be? A Controlled Within-Family Study of Size, Precision, Reasoning, and Retrieval for Text-to-SQL on Hospital Data* (IEEE Access).

This branch holds only the material behind the paper. The full MedLens application, including the web interface, is on the `main` branch.

## Start here

**[`MedLens_Paper_Experiments.ipynb`](MedLens_Paper_Experiments.ipynb)** reproduces every table and figure in the paper from the saved results, with the outputs already included. It is split into sections that follow the paper:

1. Setup and definitions
2. The held-out test set
3. Models compared
4. Model size within each family
5. Weight precision (FP8 vs BF16)
6. Reasoning mode
7. Embedding model
8. Retrieved context
9. Context window
10. End-to-end system
11. External validation on EHRSQL 2024
12. Error analysis by category
13. Worked example
14. Check against the paper's numbers
15. Extra: memory and response time
16. How the results were produced

The notebook needs no GPU, database or model. To run it again:

```bash
pip install -r requirements.txt pandas matplotlib jupyter
jupyter notebook MedLens_Paper_Experiments.ipynb
```

## Contents

| Path | What it holds |
|---|---|
| `experiments/` | the experiment scripts: test set, runs with vLLM, EHRSQL validation, statistics, paper tables and figures |
| `experiments/results/` | one JSONL file per run (3 runs per configuration), retrieval metrics, latency and `paper_numbers.json` |
| `evaluation/` | the 135-question test set, the 33-scenario quality set and the end-to-end results |
| `backend/app/` | the MedLens pipeline that the experiments evaluate (prompt, context builder, validator, MySQL access) |
| `knowledge_base/`, `database/`, `Data/raw/` | the knowledge base (268 chunks), the database schema and the synthetic hospital data |

`experiments/README.md` and `experiments/DESIGN.md` describe the experiment design and the reasons for each model choice.

## Running the experiments again

The runs need one GPU with 32 GB of memory (we used an RTX 5090), vLLM, MySQL loaded with the MedLens data, and the EHRSQL 2024 files. Section 16 of the notebook lists the commands in order.

## Data

The MedLens database uses synthetic hospital records from a public dataset (CC BY-SA 4.0). EHRSQL 2024 and its MIMIC-IV demo database are publicly available under their own licenses.
