"""Hook PreToolUse do Claude Code: comando que usa a placa de vídeo tem de passar pela fila.

Lê o JSON do hook no stdin. Se o comando for carregar modelo na placa por fora da fila, nega e devolve ao
Claude o comando certo. Só olha o que é executado: ler, buscar ou editar um arquivo que fala de GPU passa.
Na dúvida, ou em qualquer erro daqui, deixa passar.
"""
import json
import ntpath
import os
import re
import sys

from .comum import CONFIG

LIVRE = "SEM_GPU"  # escrito no comando (SEM_GPU=1 comando), diz que ele não usa a placa
MAX_LIDO = 400_000

# Programas que são, eles próprios, um modelo rodando.
PROGRAMAS = re.compile(r"^(llama-(server|cli|bench|perplexity|mtmd-cli|run|tts)|koboldcpp.*|whisper(-cli|x|-ctranslate2|-faster)?|"
                       r"faster-whisper.*|sd-cli|accelerate|torchrun|vllm)$")
# Scripts e módulos conhecidos cujo arquivo de entrada nem sempre fala da placa.
ENTRADAS = re.compile(r"(^|[\\/])wgp\.py$|comfyui[\\/](.*[\\/])?main\.py$|^(whisper|whisperx|voxcpm.*|vllm.*|llama_cpp.*|accelerate.*)$", re.I)
# Módulos que só existem para carregar modelo na placa; config.json acrescenta os seus em "modulos_gpu".
MODULOS = {"llama_cpp", "whisperx", *CONFIG.get("modulos_gpu", [])}
PORTA_VOZ = (re.findall(r":(\d+)", CONFIG.get("voicestudio") or "") or [None])[0]  # quem pede áudio ao Voice Studio também usa a placa
CODIGO = re.compile(r"""\.cuda\(|["']cuda(:\d)?["']|\bfrom_pretrained\(|\bWhisperModel\(|whisper\.load_model\(|"""
                    r"""CUDAExecutionProvider|""" + "|".join(rf"\b{re.escape(m)}\b" for m in sorted(MODULOS)))
CPU = re.compile(r"""device\s*=\s*["']cpu["']|["']--device["'],\s*["']cpu["']|--device[= ]cpu|CUDA_VISIBLE_DEVICES["'\]\s]*=\s*["']*(-1|["'\s])""")
SO_AJUDA = {"--help", "-h", "--version", "-V", "--dry-run"}
PALAVRAS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "&", "exec", "nohup", "time", "command", "start", "start-process", "env",
            "winpty", "nice"}
def _pede_voz(texto):
    return bool(PORTA_VOZ) and f":{PORTA_VOZ}/generate" in texto


_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n(.*?)\n\s*\2(?=\n|$|\))", re.S)
_AQUI = re.compile(r"@(['\"])\r?\n(.*?)\r?\n\1@", re.S)


def pedacos(texto):
    """Comandos simples de uma linha de shell, cada um como lista de palavras (aspas respeitadas)."""
    todos, atual, palavra, aspas, tem = [], [], "", None, False
    i, n = 0, len(texto)
    while i <= n:
        c = texto[i] if i < n else "\n"
        if aspas and i < n:
            if c == aspas:
                aspas = None
            elif c == "\\" and aspas == '"' and texto[i + 1:i + 2] in ('"', "\\"):
                i += 1
                palavra += texto[i]
            else:
                palavra += c
        elif c in "'\"":
            aspas, tem = c, True
        elif c in "\\`" and texto[i + 1:i + 2] in ("\n", "\r"):  # linha que continua
            i += 2 if texto[i + 1:i + 3] == "\r\n" else 1
        elif c == "#" and not palavra and not tem:
            while i < n and texto[i] != "\n":
                i += 1
            continue
        elif c in " \t\r\n;|&()":
            if palavra or tem:
                atual.append(palavra)
            palavra, tem = "", False
            redireciona = c == "&" and (texto[i - 1:i] == ">" or texto[i + 1:i + 2] == ">")
            if c not in " \t\r" and not redireciona and atual:
                todos.append(atual)
                atual = []
        else:
            palavra += c
        i += 1
    if atual:
        todos.append(atual)
    return todos


def _marcas(codigo):
    """(carrega modelo, pede a placa pelo nome, pede só a CPU), pelo que o Python executa e não por texto entre aspas."""
    import ast  # pesado, e só precisa dele quem roda Python que fala da placa
    try:
        arvore = ast.parse(codigo)
    except (SyntaxError, ValueError, RecursionError):
        return bool(CODIGO.search(codigo)) or _pede_voz(codigo), bool(re.search(r"""["']cuda|\.cuda\(""", codigo)) or _pede_voz(codigo), bool(CPU.search(codigo))
    textos = {n.value for n in ast.walk(arvore) if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 200}
    chamadas = set()
    for n in ast.walk(arvore):
        if isinstance(n, ast.Call):
            nome = getattr(n.func, "attr", None) or getattr(n.func, "id", "")
            dono = getattr(getattr(n.func, "value", None), "id", "")
            chamadas.add(f"{dono}.{nome}" if nome == "load_model" else nome)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            nomes = [n.module or ""] if isinstance(n, ast.ImportFrom) else [a.name for a in n.names]
            chamadas.update(x for x in nomes if x in MODULOS)
    voz = bool(PORTA_VOZ) and (any(re.match(rf"https?://\S+:{PORTA_VOZ}/generate", t) for t in textos)
                               or "/generate" in textos and any(re.match(rf"https?://\S+:{PORTA_VOZ}/?$", t) for t in textos))
    placa = voz or "cuda" in chamadas or any(re.match(r"^cuda(:\d)?$", t) for t in textos)
    modelo = placa or bool(chamadas & ({"from_pretrained", "WhisperModel", "whisper.load_model"} | MODULOS))
    return modelo, placa, bool(CPU.search(codigo))


def _nome(programa):
    return re.sub(r"\.(exe|cmd|bat)$", "", ntpath.basename(programa).lower())


class Analise:
    def __init__(self, cwd, escritos=None):
        self.cwd = cwd or os.getcwd()
        self.vars = {"HOME": os.path.expanduser("~"), "USERPROFILE": os.path.expanduser("~")}
        self.escritos = escritos if escritos is not None else {}  # arquivos que o próprio comando cria antes de rodar
        self.cpu = False

    def _abre(self, texto):
        for _ in range(2):
            texto = re.sub(r"\$(?:env:)?\{?(\w+)\}?", lambda m: self.vars.get(m[1], m[0]), texto)
        return texto

    def _caminho(self, p):
        p = self._abre(p)
        m = re.match(r"^/([a-zA-Z])(/|$)", p)
        if m:
            p = f"{m[1]}:/{p[3:]}"
        return os.path.normpath(os.path.join(self.cwd, os.path.expanduser(p)))

    def _le(self, caminho):
        chave = os.path.normcase(caminho)
        if chave in self.escritos:
            return self.escritos[chave]
        try:
            with open(caminho, encoding="utf-8", errors="replace") as a:
                return a.read(MAX_LIDO)
        except (OSError, ValueError):
            return None

    def _codigo(self, texto, pasta, fundo=2, vistos=None):
        """O código e os módulos vizinhos que ele importa."""
        vistos = vistos if vistos is not None else set()
        partes = [texto]
        if fundo and pasta:
            # import dentro de função fica de fora: um programa de vários comandos nem sempre chega nele
            for m in re.finditer(r"^(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))", texto, re.M):
                for nome in (m[1] or m[2]).split(","):
                    nome = nome.split()[0] if nome.split() else ""
                    arq = os.path.join(pasta, *nome.split(".")) + ".py"
                    if nome and arq not in vistos:
                        vistos.add(arq)
                        t = self._le(arq)
                        if t:
                            partes.append(self._codigo(t, os.path.dirname(arq), fundo - 1, vistos))
        return "\n".join(partes)

    def _usa(self, codigo):
        """O código carrega modelo na placa sem entrar na fila?"""
        if "fila_gpu" in codigo or not CODIGO.search(codigo) and "/generate" not in codigo:
            return False
        modelo, placa, cpu = _marcas(codigo)
        return placa or modelo and not cpu

    def _python(self, args, corpo):
        if SO_AJUDA & set(args) and "-c" not in args:
            return False
        cpu = self.cpu or bool(CPU.search(" ".join(args) + " "))
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-c":
                return self._usa(args[i + 1] if i + 1 < len(args) else "") and not cpu
            if a == "-m":
                modulo = args[i + 1] if i + 1 < len(args) else ""
                if modulo in ("pip", "venv", "unittest", "pytest", "py_compile", "json.tool", "http.server"):
                    return False
                if ENTRADAS.search(modulo):
                    return not cpu
                texto = self._le(self._caminho(modulo.replace(".", "/") + ".py"))
                return bool(texto) and self._usa(self._codigo(texto, self.cwd)) and not cpu
            if a in ("-X", "-W"):
                i += 1
            elif a == "-":
                break
            elif not a.startswith("-"):
                if cpu:
                    return False
                arq = self._caminho(a)
                if ENTRADAS.search(arq):
                    return True
                texto = self._le(arq)
                resto = " ".join(args[i + 1:])
                if texto is None:
                    return bool(re.search(r"--device[= ]cuda", resto))
                codigo = self._codigo(texto, os.path.dirname(arq))
                return self._usa(codigo) or ("fila_gpu" not in codigo and bool(re.search(r"--device[= ]cuda", resto)))
            i += 1
        return bool(corpo) and self._usa(self._codigo(corpo, self.cwd)) and not cpu

    def _simples(self, p, corpo, fundo):
        p = [self._abre(x) for x in p]
        while p:
            m = re.match(r"^(?:\$env:)?\$?(\w+)=(.*)$", p[0], re.S)
            if m:
                valor = m[2] or (p[1] if len(p) == 2 and p[0].startswith("$") else "")
                self.vars[m[1]] = valor
                if m[1] == "CUDA_VISIBLE_DEVICES" and valor in ("", "-1"):
                    self.cpu = True
                p = p[1:]
            elif len(p) >= 3 and p[0].startswith("$") and p[1] == "=":
                chave = re.sub(r"^\$(env:)?", "", p[0])
                self.vars[chave] = p[2]
                if chave == "CUDA_VISIBLE_DEVICES" and p[2] in ("", "-1"):
                    self.cpu = True
                p = p[2:] if len(p) > 3 else []
            elif p[0].lower() in PALAVRAS:
                p = p[1:]
            elif p[0] == "timeout" and len(p) > 2:
                p = p[1:]
                while p and (p[0].startswith("-") or re.match(r"^\d+(\.\d+)?[smh]?$", p[0])):
                    p = p[1:]
            else:
                break
        if p and p[0].lower() in ("-filepath", "-wait", "-nonewwindow"):
            p = p[1:]
        if not p:
            return False
        nome, args = _nome(p[0]), p[1:]
        if nome in ("cd", "set-location", "pushd", "sl", "chdir"):
            destinos = [a for a in args if not a.startswith("-") and a.lower() != "/d"]
            if destinos:
                self.cwd = self._caminho(destinos[0])
            return False
        if nome == "export":
            return any(self._simples([a], None, fundo) for a in args)
        if nome in ("set-content", "out-file"):  # Set-Content arquivo.py $codigo
            valor = next((a for a in args if "\n" in a), corpo)
            alvo = next((a for a in args if re.search(r"\.(py|ps1|sh|cmd|bat)$", a)), None)
            if valor and alvo:
                self.escritos[os.path.normcase(self._caminho(alvo))] = valor
            return False
        if nome == "gpu" or SO_AJUDA & set(args[:1]):
            return False
        if nome in ("uv", "uvx"):
            if nome == "uv" and args[:1] != ["run"]:
                return False
            for i, a in enumerate(args):
                if re.match(r"^python[\d.]*(\.exe)?$", a) and args[i - 1] not in ("--python", "-p", "--with"):
                    return self._python(args[i + 1:], corpo)
                if a.endswith(".py"):
                    return self._python(args[i:], corpo)
                if PROGRAMAS.match(_nome(a)) and args[i - 1] != "--with":
                    return not CPU.search(" ".join(args) + " ")
            return False
        if re.match(r"^(python[\d.]*w?|py)$", nome) or p[0].startswith("$") and any(a.endswith(".py") for a in args):
            return self._python(args, corpo)
        if PROGRAMAS.match(nome):
            sem_camadas = re.search(r"(-ngl|--n-gpu-layers|--gpu-layers)[= ]0(\s|$)", " ".join(args))
            return not (self.cpu or sem_camadas or CPU.search(" ".join(args) + " "))
        if nome == "ollama":
            return args[:1] == ["run"]
        if nome in ("curl", "wget", "invoke-restmethod", "invoke-webrequest", "irm", "iwr"):
            return any(map(_pede_voz, args))
        if fundo:
            if nome in ("bash", "sh", "cmd", "powershell", "pwsh"):
                for i, a in enumerate(args):
                    if re.match(r"^(-l?i?c|/c|-command)$", a, re.I):
                        return self.usa(" ".join(args[i + 1:]) if nome != "bash" else (args[i + 1] if i + 1 < len(args) else ""), fundo - 1)
                p = [a for a in args if not a.startswith(("-", "/")) or re.match(r"^/[a-zA-Z]/", a)] or [""]
            if re.search(r"\.(cmd|bat|sh|ps1)$", p[0], re.I):
                arq = self._caminho(p[0])
                texto = self._le(arq)
                if texto and "fila_gpu" not in texto:
                    if p[0].lower().endswith((".cmd", ".bat")):
                        texto = re.sub(r"(?im)^\s*@?(rem\b.*|::.*)$", "", texto).replace("%~dp0", os.path.dirname(arq) + os.sep)
                        texto = re.sub(r"(?m)^\s*@", "", texto)
                    dentro = Analise(self.cwd, self.escritos)
                    dentro.cpu = self.cpu
                    return dentro.usa(texto, fundo - 1)
        return False

    def usa(self, comando, fundo=2):
        corpos = []

        def guarda(m):
            corpos.append(m[4])
            return f" __corpo{len(corpos) - 1}__ {m[3]}"

        texto = _HEREDOC.sub(guarda, comando)
        texto = re.sub(r"\$\(\s*cygpath\s+(?:-\w+\s+)*\"?([^()\"]+?)\"?\s*\)", r"\1", texto)
        texto = re.sub(r"\$\(\s*pwd[^()]*\)", ".", texto)
        textos = []
        texto = _AQUI.sub(lambda m: textos.append(m[2]) or f" __texto{len(textos) - 1}__ ", texto)
        anterior = None
        for p in pedacos(texto):
            p = [textos[int(a[7:-2])] if re.match(r"^__texto\d+__$", a) else a for a in p]
            corpo = anterior if anterior and "\n" in anterior else None  # @'...'@ | python -
            anterior = p[0] if len(p) == 1 else None
            veio = corpo
            for a in list(p):
                m = re.match(r"^__corpo(\d+)__$", a)
                if m:
                    corpo = corpos[int(m[1])]
                    p.remove(a)
            if corpo is not veio:  # cat > arquivo <<EOF
                for i, a in enumerate(p):
                    alvo = re.match(r"^>>?(.*)$", a)
                    if alvo and (alvo[1] or i + 1 < len(p)):
                        self.escritos[os.path.normcase(self._caminho(alvo[1] or p[i + 1]))] = corpo
            if p and self._simples(p, corpo, fundo):
                return True
        return False


def usa_gpu(comando, cwd=None):
    if LIVRE in comando:
        return False
    return Analise(cwd).usa(comando)


def recado(ferramenta):
    livre = f"$env:{LIVRE}=1; <comando>" if ferramenta == "PowerShell" else f"{LIVRE}=1 <comando>"
    t = (
        "Este comando usa a placa de vídeo e tem de entrar na fila da GPU. Nada foi executado. Rode de novo assim, em segundo plano "
        "(run_in_background):\n"
        '  gpu run --nome "<o que é>" --min <minutos estimados> --vram <MB que usa> -- <programa> <argumentos>\n'
        "Ponha dentro do gpu run só o programa que usa a placa; cd, variáveis e o resto ficam fora. Ele espera a vez e começa sozinho. "
        "Diga ao usuário quem está na frente e quanto falta, sem pedir autorização para usar a fila.\n"
        "Servidor de modelo (llama-server etc.) segura a vez enquanto estiver aberto: feche assim que terminar.\n"
        f"Só se o comando não usa a placa: {livre}")
    try:
        from .consulta import status, texto  # só agora: quase todo comando passa sem precisar da fila
        t += "\n\nFila agora:\n" + texto(status())
    except Exception:
        pass
    return t


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        e = json.load(sys.stdin)
        comando = (e.get("tool_input") or {}).get("command")
        if not isinstance(comando, str) or not usa_gpu(comando, e.get("cwd")):
            return
        saida = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": recado(e.get("tool_name"))}
    except Exception:
        return
    print(json.dumps({"hookSpecificOutput": saida}, ensure_ascii=False))

