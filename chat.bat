@echo off
REM Abre el chat por consola con el agente securebank_consultas de watsonx Orchestrate
wsl -e bash -lc "source ~/wxo/bin/activate && orchestrate env activate securebank >/dev/null && python3 /mnt/c/Users/Juancho/core-bancario/chat_securebank.py"
