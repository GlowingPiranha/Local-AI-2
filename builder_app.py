import os
import sys
import json
import time
import uuid
import socket
import subprocess
import threading
import urllib.request
from datetime import datetime
import customtkinter as ctk
from openai import OpenAI

# 1. Percorsi base (funziona sia da .py che da .exe)
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

WORKSPACE = os.path.join(APP_DIR, "workspace")
CHATS_DIR = os.path.join(APP_DIR, "chats")
os.makedirs(WORKSPACE, exist_ok=True)
os.makedirs(CHATS_DIR, exist_ok=True)

# 2. Percorsi Eseguibili e Modello
LLAMA_SERVER_EXE = r"C:\LocalAI\llama\llama-server.exe"
MODEL_PATH = r"C:\LocalAI\models\Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf"
GODOT_EXE = r"C:\AI\Godot\Godot_v4.7.2-stable_win64_console.exe"
FREECAD_CMD = r"C:\Program Files\FreeCAD 1.0\bin\FreeCADCmd.exe"

SERVER_PORT = 8080

# Contesto desiderato per llama-server. Deve coincidere con il parametro "-c"
# anche quando il server viene avviato manualmente: il Builder non può
# modificare il contesto di un server già attivo.
MAX_CTX = 16384
OUTPUT_RESERVE = 2048
CONTEXT_MARGIN = 512
CONTEXT_BUDGET = MAX_CTX - OUTPUT_RESERVE - CONTEXT_MARGIN  # 13824 token stimati
MAX_TOOL_OUTPUT_CHARS = 12000
MAX_AGENT_STEPS = 15
CREATE_NO_WINDOW = 0x08000000

client = OpenAI(
    base_url=f"http://localhost:{SERVER_PORT}/v1",
    api_key="local",
)


# 3. Strumenti Autonomi
def workspace_path(rel_path: str) -> str:
    """Risolvi un percorso relativo impedendo l'uscita dalla workspace."""
    if not rel_path or os.path.isabs(rel_path):
        raise ValueError("Il percorso deve essere relativo alla workspace.")
    base = os.path.abspath(WORKSPACE)
    full_path = os.path.abspath(os.path.join(base, rel_path))
    if os.path.commonpath([base, full_path]) != base:
        raise ValueError("Percorso non consentito: fuori dalla workspace.")
    return full_path


def write_file(rel_path: str, content: str) -> str:
    full_path = workspace_path(rel_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(content)
    return f"Wrote {len(content)} chars to {rel_path}"


def read_file(rel_path: str) -> str:
    full_path = workspace_path(rel_path)
    if not os.path.exists(full_path):
        return f"Error: {rel_path} does not exist."
    with open(full_path, "r", encoding="utf-8") as f:
        return f.read()


def list_files(sub_dir: str = "") -> str:
    target = workspace_path(sub_dir) if sub_dir else WORKSPACE
    if not os.path.exists(target):
        return f"Error: {sub_dir} does not exist."
    items = []
    for root, _, files in os.walk(target):
        for fn in files:
            items.append(os.path.relpath(os.path.join(root, fn), WORKSPACE))
    return "\n".join(items) if items else "(cartella vuota)"


def run_godot_script(project_rel_dir: str, script_res_path: str) -> str:
    """Esegue SOLO uno script builder che estende SceneTree/MainLoop."""
    proj_dir = workspace_path(project_rel_dir)
    if not os.path.isfile(GODOT_EXE):
        return f"Error: Godot executable not found at {GODOT_EXE}"
    if not os.path.isfile(os.path.join(proj_dir, "project.godot")):
        return f"Error: project.godot non trovato in {proj_dir}"
    normalized = script_res_path.replace("\\\\", "/")
    if not normalized.startswith("res://") or ".." in normalized.split("/"):
        return "Error: script_res_path deve essere un percorso res:// valido."
    res = subprocess.run(
        [GODOT_EXE, "--headless", "--path", proj_dir, "--script", script_res_path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=CREATE_NO_WINDOW, timeout=180,
    )
    return f"Exit code: {res.returncode}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


def verify_godot_project(project_rel_dir: str) -> str:
    """Verifica un progetto Godot normale; non passa script di gioco a --script."""
    proj_dir = workspace_path(project_rel_dir)
    if not os.path.isfile(GODOT_EXE):
        return f"Error: Godot executable not found at {GODOT_EXE}"
    if not os.path.isfile(os.path.join(proj_dir, "project.godot")):
        return f"Error: project.godot non trovato in {proj_dir}"

    results = []
    checks = (
        ("EDITOR/IMPORT", [GODOT_EXE, "--headless", "--editor", "--path", proj_dir, "--quit"]),
        ("RUNTIME", [GODOT_EXE, "--headless", "--path", proj_dir, "--quit-after", "3"]),
    )
    for label, command in checks:
        try:
            res = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", creationflags=CREATE_NO_WINDOW, timeout=180,
            )
            results.append(
                f"{label} - Exit code: {res.returncode}\n"
                f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
            )
            if res.returncode != 0:
                break
        except subprocess.TimeoutExpired:
            results.append(f"{label} - TIMEOUT dopo 180 secondi.")
            break
    return "\n\n".join(results)


def run_freecad(script_rel_path: str) -> str:
    script_path = workspace_path(script_rel_path)
    if not os.path.exists(FREECAD_CMD):
        return f"Error: FreeCAD executable not found at {FREECAD_CMD}"
    res = subprocess.run(
        [FREECAD_CMD, script_path],
        capture_output=True,
        text=True,
        cwd=WORKSPACE,
        creationflags=CREATE_NO_WINDOW,
    )
    return f"Exit code: {res.returncode}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file inside the workspace (.gd, .tscn, .py, .cs, .godot).",
            "parameters": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["rel_path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read an existing file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"rel_path": {"type": "string"}},
                "required": ["rel_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List all files inside the workspace or a project subfolder.",
            "parameters": {
                "type": "object",
                "properties": {"sub_dir": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_godot_script",
            "description": "Esegue esclusivamente uno script builder temporaneo Godot che estende SceneTree o MainLoop e salva scene/risorse. NON passare qui Player.gd, Enemy.gd o altri script di gioco: per verificare un progetto usare verify_godot_project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_rel_dir": {"type": "string"},
                    "script_res_path": {"type": "string"},
                },
                "required": ["project_rel_dir", "script_res_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_godot_project",
            "description": "Verifica un progetto Godot già creato: importa le risorse e avvia il progetto headless. Usare per controllare project.godot, scene e normali script .gd; NON per eseguire script builder.",
            "parameters": {
                "type": "object",
                "properties": {"project_rel_dir": {"type": "string"}},
                "required": ["project_rel_dir"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_freecad",
            "description": "Execute a Python script in FreeCADCmd.exe to generate 3D parts (.step/.stl).",
            "parameters": {
                "type": "object",
                "properties": {"script_rel_path": {"type": "string"}},
                "required": ["script_rel_path"],
            },
        },
    },
]

SYSTEM_PROMPT = """You are an autonomous Game Engine and 3D CAD builder running locally.
You have tools to list, read, and write files, and execute Godot 4 or FreeCAD headlessly.
Respond to the user in the same language they use (e.g., Italian if they write in Italian).

Rules:
1. Dopo ogni tool, leggi l'output completo. Se trovi errori, correggili e riprova; non dichiarare completato un progetto non verificato.
2. DIFFERENZA FONDAMENTALE TRA I TOOL GODOT:
   - `run_godot_script`: SOLO per script builder temporanei che estendono `SceneTree` (o `MainLoop`) e costruiscono/salvano scene.
   - `verify_godot_project`: per verificare un progetto Godot normale già scritto. Passagli la cartella del progetto, MAI `Player.gd`, `Enemy.gd` o altri script di gioco.
   - Non usare `--script` per avviare uno script di gioco collegato a una scena: Godot lo interpreta come script autonomo e richiede `SceneTree`/`MainLoop`.
3. Nei builder script Godot 4, aggiungi i nodi con `parent.add_child(child)` e poi imposta `child.owner = root`. Salva con `PackedScene.new()`, `packed.pack(root)` e `ResourceSaver.save(packed, "res://...")`.
4. Dopo aver creato o modificato un progetto Godot, esegui `verify_godot_project` sulla cartella del progetto e correggi gli errori riportati.
5. Nei script FreeCAD, importa FreeCAD e Part, crea un documento, esegui `recompute()` ed esporta in .step o .stl."""


# 4. Interfaccia Chat Stile WhatsApp + Contatore Token + 3 Righe Attività
class AutonomousChatApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Local AI Builder")
        self.geometry("1100x740")
        ctk.set_appearance_mode("dark")

        self.server_process = None
        self.server_ready = False
        self.is_generating = False
        self.thinking_active = False
        self.thinking_dots = 0

        self.current_chat_id = None
        self.chat_title = "Nuova Chat"
        self.messages = []
        self.display_log = []
        self.recent_actions = []
        self.used_tokens = 0

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # --- SIDEBAR SINISTRA (Cronologia Chat) ---
        self.sidebar = ctk.CTkFrame(self, width=240, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        self.new_chat_btn = ctk.CTkButton(
            self.sidebar,
            text="+ Nuova Chat",
            height=36,
            font=("Segoe UI", 13, "bold"),
            command=self.create_new_chat,
        )
        self.new_chat_btn.pack(fill="x", padx=12, pady=(12, 8))

        history_lbl = ctk.CTkLabel(
            self.sidebar,
            text="CRONOLOGIA CHAT",
            text_color="#9CA3AF",
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        )
        history_lbl.pack(fill="x", padx=14, pady=(4, 4))

        self.history_scroll = ctk.CTkScrollableFrame(self.sidebar, fg_color="transparent")
        self.history_scroll.pack(fill="both", expand=True, padx=6, pady=(0, 12))

        # --- AREA PRINCIPALE DESTRA ---
        self.main_area = ctk.CTkFrame(self, fg_color="transparent")
        self.main_area.grid(row=0, column=1, sticky="nsew")

        # 1) Barra Superiore: Stato Motore + Contatore Token
        top_bar = ctk.CTkFrame(self.main_area, height=40)
        top_bar.pack(fill="x", padx=12, pady=(12, 6))

        self.status_label = ctk.CTkLabel(
            top_bar,
            text="Avvio motore AI in background...",
            text_color="#FBBF24",
            font=("Segoe UI", 12, "bold"),
        )
        self.status_label.pack(side="left", padx=12, pady=6)

        self.token_label = ctk.CTkLabel(
            top_bar,
            text=f"Contesto: 0 / {MAX_CTX}",
            text_color="#60A5FA",
            font=("Consolas", 12, "bold"),
        )
        self.token_label.pack(side="right", padx=12, pady=6)

        # 2) Area Fumetti Chat (Stile WhatsApp)
        self.chat_scroll = ctk.CTkScrollableFrame(
            self.main_area, fg_color="#111317", corner_radius=10
        )
        self.chat_scroll.pack(fill="both", expand=True, padx=12, pady=4)

        # Label animata "Sto pensando..."
        self.thinking_label = ctk.CTkLabel(
            self.main_area,
            text="",
            text_color="#34D399",
            font=("Segoe UI", 12, "italic"),
            anchor="w",
        )
        self.thinking_label.pack(fill="x", padx=16, pady=(2, 2))

        # 3) Riquadro Fisso a 3 Righe (Attività Live)
        activity_frame = ctk.CTkFrame(self.main_area, fg_color="#1A1D24", corner_radius=8)
        activity_frame.pack(fill="x", padx=12, pady=(2, 6))

        act_header = ctk.CTkLabel(
            activity_frame,
            text="ATTIVITÀ IN CORSO (ULTIME 3 AZIONI)",
            text_color="#9CA3AF",
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        )
        act_header.pack(fill="x", padx=10, pady=(4, 0))

        self.activity_box = ctk.CTkTextbox(
            activity_frame,
            height=58,
            font=("Consolas", 11),
            fg_color="transparent",
            text_color="#D1D5DB",
            wrap="none",
        )
        self.activity_box.pack(fill="x", padx=6, pady=(0, 4))
        self.activity_box.insert("1.0", "In attesa di istruzioni...\n\n")
        self.activity_box.configure(state="disabled")

        # 4) Barra di Input Inferiore
        bottom_bar = ctk.CTkFrame(self.main_area)
        bottom_bar.pack(fill="x", padx=12, pady=(0, 12))

        self.input_box = ctk.CTkTextbox(
            bottom_bar, height=64, font=("Segoe UI", 13), wrap="word"
        )
        self.input_box.pack(side="left", fill="x", expand=True, padx=(8, 8), pady=8)
        self.input_box.bind("<Return>", self.on_enter_key)

        self.send_btn = ctk.CTkButton(
            bottom_bar,
            text="Invia",
            width=100,
            height=48,
            state="disabled",
            command=self.send_message,
        )
        self.send_btn.pack(side="right", padx=(0, 8), pady=8)

        # Carica chat esistenti o creane una nuova
        existing = self.list_saved_chats()
        if existing:
            self.load_chat(existing[0]["id"])
        else:
            self.create_new_chat()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        threading.Thread(target=self.ensure_server_running, daemon=True).start()

    # --- Aggiornamento Riquadro 3 Righe & Animazione "Sto pensando..." ---
    def push_activity(self, line: str):
        self.recent_actions.append(line)
        self.recent_actions = self.recent_actions[-3:]

        def _render():
            self.activity_box.configure(state="normal")
            self.activity_box.delete("1.0", "end")
            padded = self.recent_actions + [""] * (3 - len(self.recent_actions))
            self.activity_box.insert("1.0", "\n".join(padded))
            self.activity_box.configure(state="disabled")

        self.after(0, _render)

    def start_thinking_animation(self):
        self.thinking_active = True
        self.thinking_dots = 0
        self._animate_thinking()

    def _animate_thinking(self):
        if not self.thinking_active:
            self.thinking_label.configure(text="")
            return
        dots = "." * ((self.thinking_dots % 3) + 1)
        self.thinking_label.configure(text=f"Sto pensando e lavorando{dots}")
        self.thinking_dots += 1
        self.after(450, self._animate_thinking)

    def stop_thinking_animation(self):
        self.thinking_active = False
        self.after(0, lambda: self.thinking_label.configure(text=""))

    def update_token_counter(self, tokens: int):
        self.used_tokens = tokens
        pct = int((tokens / MAX_CTX) * 100)
        color = "#34D399" if pct < 70 else ("#FBBF24" if pct < 90 else "#EF4444")
        self.after(
            0,
            lambda: self.token_label.configure(
                text=f"Contesto: {tokens} / {MAX_CTX} ({pct}%)", text_color=color
            ),
        )

    def estimate_tokens(self, messages=None) -> int:
        """
        Stima prudente dell'occupazione del prompt.
        Non è il tokenizer esatto di Qwen: include anche un piccolo overhead
        per messaggio e struttura JSON, così da non usare tutto il contesto.
        """
        source = self.messages if messages is None else messages
        total_chars = sum(
            len(json.dumps(m, ensure_ascii=False, separators=(",", ":")))
            for m in source
        )
        return max(1, (total_chars + 2) // 3 + len(source) * 4)

    def _conversation_turns(self, history):
        """
        Divide la cronologia in turni completi: ogni turno inizia con un
        messaggio user e comprende tutte le risposte assistant/tool fino
        al messaggio user successivo. In questo modo non separa una
        tool_call dalla relativa risposta tool.
        """
        turns = []
        prefix = []
        current = None

        for message in history:
            if message.get("role") == "user":
                if current is not None:
                    turns.append(current)
                current = [message]
            elif current is None:
                prefix.append(message)
            else:
                current.append(message)

        if current is not None:
            if prefix:
                current = prefix + current
            turns.append(current)
        elif prefix:
            turns.append(prefix)

        return turns

    def drop_oldest_complete_turn(self):
        """Elimina un intero vecchio turno, mai la richiesta più recente."""
        if not self.messages:
            return False

        system_msg = self.messages[0]
        history = self.messages[1:]
        turns = self._conversation_turns(history)

        if len(turns) <= 1:
            return False

        self.messages = [system_msg] + [
            message for turn in turns[1:] for message in turn
        ]
        self.save_current_chat()
        return True

    @staticmethod
    def _shorten_tool_output(content, max_chars):
        content = str(content)
        if len(content) <= max_chars:
            return content

        marker = (
            "\n\n[OUTPUT RIDOTTO AUTOMATICAMENTE PER RISPARMIARE "
            "IL CONTESTO: parte centrale omessa]\n\n"
        )
        available = max(0, max_chars - len(marker))
        head = int(available * 0.72)
        tail = available - head
        return content[:head] + marker + (content[-tail:] if tail else "")

    def compact_current_turn_tool_outputs(self):
        """
        Se anche la richiesta corrente è troppo grande, riduce gradualmente
        gli output dei tool del turno corrente. Mantiene intatti tool_call,
        ID e risposte necessarie al protocollo OpenAI.
        """
        if not self.messages:
            return False

        system_msg = self.messages[0]
        turns = self._conversation_turns(self.messages[1:])
        if not turns:
            return False

        current_turn = turns[-1]
        changed = False

        for limit in (6000, 3500, 1800, 900, 450):
            for message in current_turn:
                if message.get("role") == "tool":
                    old_content = message.get("content", "")
                    new_content = self._shorten_tool_output(old_content, limit)
                    if new_content != old_content:
                        message["content"] = new_content
                        changed = True

            prepared = [system_msg] + [
                item for turn in turns for item in turn
            ]
            self.messages = prepared
            if self.estimate_tokens(prepared) <= CONTEXT_BUDGET:
                break

        if changed:
            self.save_current_chat()
        return changed

    def prepare_messages_for_request(self):
        """
        Prepara il prompt entro il budget:
        1) mantiene sempre il system prompt;
        2) rimuove solo turni completi più vecchi;
        3) se serve, compatta gli output tool del turno corrente;
        4) non taglia mai la richiesta utente corrente.
        """
        if not self.messages:
            self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if self.messages[0].get("role") != "system":
            self.messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})

        while self.estimate_tokens(self.messages) > CONTEXT_BUDGET:
            if not self.drop_oldest_complete_turn():
                break

        if self.estimate_tokens(self.messages) > CONTEXT_BUDGET:
            self.compact_current_turn_tool_outputs()

        estimate = self.estimate_tokens(self.messages)
        self.update_token_counter(estimate)

        if estimate > CONTEXT_BUDGET:
            raise ValueError(
                "Il turno corrente supera il budget del contesto anche dopo "
                "la pulizia automatica della cronologia e la riduzione degli "
                f"output dei tool. Stima: {estimate} token; budget: "
                f"{CONTEXT_BUDGET}; contesto server configurato: {MAX_CTX}. "
                "Riduci la richiesta o suddividi il lavoro in più messaggi."
            )

        return list(self.messages)

    # --- Fumetti Chat Stile WhatsApp ---
    def add_chat_bubble(self, sender: str, text: str):
        row = ctk.CTkFrame(self.chat_scroll, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=5)

        if sender == "YOU":
            bubble = ctk.CTkFrame(row, fg_color="#005C4B", corner_radius=12)
            bubble.pack(side="right", anchor="e", padx=(90, 4))
            lbl_who = ctk.CTkLabel(
                bubble, text="Tu", text_color="#A7F3D0", font=("Segoe UI", 10, "bold")
            )
            lbl_who.pack(anchor="e", padx=12, pady=(6, 0))
            lbl_msg = ctk.CTkLabel(
                bubble,
                text=text,
                text_color="#FFFFFF",
                font=("Segoe UI", 13),
                justify="left",
                wraplength=520,
            )
            lbl_msg.pack(anchor="w", padx=12, pady=(2, 8))

        elif sender == "AI":
            bubble = ctk.CTkFrame(row, fg_color="#202C33", corner_radius=12)
            bubble.pack(side="left", anchor="w", padx=(4, 90))
            lbl_who = ctk.CTkLabel(
                bubble,
                text="AI Builder",
                text_color="#60A5FA",
                font=("Segoe UI", 10, "bold"),
            )
            lbl_who.pack(anchor="w", padx=12, pady=(6, 0))
            lbl_msg = ctk.CTkLabel(
                bubble,
                text=text,
                text_color="#F3F4F6",
                font=("Segoe UI", 13),
                justify="left",
                wraplength=520,
            )
            lbl_msg.pack(anchor="w", padx=12, pady=(2, 8))

        else:
            pill = ctk.CTkLabel(
                row,
                text=text,
                fg_color="#1F242D",
                corner_radius=8,
                text_color="#9CA3AF",
                font=("Consolas", 11),
                padx=10,
                pady=4,
            )
            pill.pack(anchor="center")

        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def render_all_bubbles(self):
        for w in self.chat_scroll.winfo_children():
            w.destroy()
        for sender, text in self.display_log:
            self.add_chat_bubble(sender, text)

    def append_chat(self, sender: str, text: str, persist: bool = True):
        if persist:
            self.display_log.append([sender, text])
            self.save_current_chat()
        self.after(0, lambda: self.add_chat_bubble(sender, text))

    # --- Salvataggio e Cambio Chat nella Sidebar ---
    def _chat_file_path(self, chat_id: str) -> str:
        return os.path.join(CHATS_DIR, f"{chat_id}.json")

    def save_current_chat(self):
        if not self.current_chat_id:
            return
        data = {
            "id": self.current_chat_id,
            "title": self.chat_title,
            "updated_at": datetime.now().isoformat(),
            "used_tokens": self.used_tokens,
            "messages": self.messages,
            "display_log": self.display_log,
        }
        with open(self._chat_file_path(self.current_chat_id), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        self.after(0, self.refresh_sidebar)

    def list_saved_chats(self):
        chats = []
        for fn in os.listdir(CHATS_DIR):
            if fn.endswith(".json"):
                try:
                    with open(os.path.join(CHATS_DIR, fn), "r", encoding="utf-8") as f:
                        chats.append(json.load(f))
                except Exception:
                    pass
        chats.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
        return chats

    def refresh_sidebar(self):
        for widget in self.history_scroll.winfo_children():
            widget.destroy()

        for chat in self.list_saved_chats():
            cid = chat["id"]
            title = chat.get("title", "Nuova Chat")
            is_active = cid == self.current_chat_id

            row = ctk.CTkFrame(
                self.history_scroll, fg_color="#2B2D31" if is_active else "transparent"
            )
            row.pack(fill="x", pady=2)

            btn = ctk.CTkButton(
                row,
                text=title[:22] + ("..." if len(title) > 22 else ""),
                anchor="w",
                fg_color="transparent",
                hover_color="#383A40",
                text_color="#FFFFFF" if is_active else "#D1D5DB",
                font=("Segoe UI", 12, "bold" if is_active else "normal"),
                command=lambda c=cid: self.load_chat(c),
            )
            btn.pack(side="left", fill="x", expand=True)

            del_btn = ctk.CTkButton(
                row,
                text="✕",
                width=26,
                height=26,
                fg_color="transparent",
                hover_color="#991B1B",
                text_color="#9CA3AF",
                command=lambda c=cid: self.delete_chat(c),
            )
            del_btn.pack(side="right", padx=(0, 2))

    def create_new_chat(self):
        if self.is_generating:
            return
        self.current_chat_id = (
            datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
        )
        self.chat_title = "Nuova Chat"
        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.display_log = []
        self.recent_actions = []
        self.push_activity("Pronto. Scrivi cosa vuoi creare.")
        self.update_token_counter(self.estimate_tokens())
        self.render_all_bubbles()
        self.save_current_chat()

    def load_chat(self, chat_id: str):
        if self.is_generating:
            return
        path = self._chat_file_path(chat_id)
        if not os.path.exists(path):
            return
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.current_chat_id = data["id"]
        self.chat_title = data.get("title", "Nuova Chat")
        self.messages = data.get(
            "messages", [{"role": "system", "content": SYSTEM_PROMPT}]
        )
        self.display_log = data.get("display_log", [])
        tokens = data.get("used_tokens") or self.estimate_tokens()
        self.update_token_counter(tokens)
        self.render_all_bubbles()
        self.refresh_sidebar()

    def delete_chat(self, chat_id: str):
        if self.is_generating:
            return
        path = self._chat_file_path(chat_id)
        if os.path.exists(path):
            os.remove(path)
        if chat_id == self.current_chat_id:
            remaining = self.list_saved_chats()
            if remaining:
                self.load_chat(remaining[0]["id"])
            else:
                self.create_new_chat()
        else:
            self.refresh_sidebar()

    def on_enter_key(self, event):
        if not (event.state & 0x1):
            self.send_message()
            return "break"

    # --- Avvio Silenzioso llama-server ---
    def is_port_open(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex(("127.0.0.1", SERVER_PORT)) == 0

    def ensure_server_running(self):
        # Se la porta è già occupata, non possiamo sapere con certezza quale
        # modello o quali parametri stia usando il processo esterno.
        server_already_running = self.is_port_open()
        if not server_already_running:
            if not os.path.exists(LLAMA_SERVER_EXE) or not os.path.exists(MODEL_PATH):
                self.after(
                    0,
                    lambda: self.status_label.configure(
                        text="Errore: llama-server.exe o modello non trovati!",
                        text_color="#EF4444",
                    ),
                )
                return

            
            cmd = [
            LLAMA_SERVER_EXE,
            "-m",
            MODEL_PATH,

    # Offload dei layer non esperti sulla GPU
            "-ngl", "99",

    # Tutti gli esperti MoE restano in RAM
            "-cmoe",

    # Cache degli esperti più utilizzati nella VRAM
            "--moe-cache-mib", "4096",

            "-c", str(MAX_CTX),
            "-fa", "on",

            "--temp", "0.7",
            "--top-p", "0.8",
            "--top-k", "20",
            "--repeat-penalty", "1.05",

            "--host", "127.0.0.1",
            "--port", str(SERVER_PORT),
            ]


            self.server_process = subprocess.Popen(
                cmd,
                cwd=os.path.dirname(LLAMA_SERVER_EXE),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )

        for _ in range(120):
            try:
                with urllib.request.urlopen(
                    f"http://localhost:{SERVER_PORT}/health", timeout=1
                ) as resp:
                    if resp.status == 200:
                        self.server_ready = True
                        self.after(
                            0,
                            lambda: (
                                self.status_label.configure(
                                    text=(
                                    "● Server già attivo (config non verificata)"
                                    if server_already_running
                                    else "● llama-server avviato da Builder"
                                ),
                                text_color="#FBBF24" if server_already_running else "#34D399"
                                ),
                                self.send_btn.configure(state="normal"),
                            ),
                        )
                        return
            except Exception:
                time.sleep(0.5)

        self.after(
            0,
            lambda: self.status_label.configure(
                text="Timeout avvio server AI", text_color="#EF4444"
            ),
        )

    # --- Ciclo Autonomo ---
    def send_message(self):
        if not self.server_ready or self.is_generating:
            return
        user_text = self.input_box.get("1.0", "end").strip()
        if not user_text:
            return

        if self.chat_title == "Nuova Chat":
            self.chat_title = user_text.splitlines()[0][:36]

        self.input_box.delete("1.0", "end")
        self.is_generating = True
        self.send_btn.configure(state="disabled")
        self.new_chat_btn.configure(state="disabled")

        self.messages.append({"role": "user", "content": user_text})
        self.append_chat("YOU", user_text, persist=True)
        self.push_activity(f"> Richiesta ricevuta: {user_text[:45]}...")
        self.start_thinking_animation()

        threading.Thread(target=self.run_agent_turn, daemon=True).start()

    def run_agent_turn(self):
        try:
            for step in range(MAX_AGENT_STEPS):
                self.push_activity(f"[Turno {step + 1}] Analisi e generazione codice...")
                request_messages = self.prepare_messages_for_request()

                retry_count = 0
                while True:
                    try:
                        resp = client.chat.completions.create(
                            model="qwen3-coder",
                            messages=request_messages,
                            tools=TOOLS,
                            temperature=0.7,
                            max_tokens=OUTPUT_RESERVE,
                        )
                        break
                    except Exception as api_error:
                        error_text = str(api_error).lower()
                        context_error = any(term in error_text for term in (
                            "context", "too many tokens", "maximum context",
                            "prompt is too long", "exceeds the available"
                        ))
                        if not context_error:
                            raise

                        retry_count += 1
                        if retry_count > 3 or not self.drop_oldest_complete_turn():
                            raise RuntimeError(
                                "llama-server ha rifiutato il prompt per "
                                "superamento del contesto. Ho già rimosso i "
                                "turni precedenti disponibili; il turno "
                                "corrente è troppo grande. Dividi il lavoro "
                                "in richieste più brevi o verifica che MAX_CTX "
                                "coincida con il parametro -c del server."
                            ) from api_error

                        self.push_activity(
                            "[CONTESTO] Rimuovo un vecchio turno e riprovo..."
                        )
                        request_messages = self.prepare_messages_for_request()

                # Il contatore mostra l'occupazione del prompt, non input+output
                # cumulativi restituiti da usage.total_tokens.
                self.update_token_counter(self.estimate_tokens(request_messages))

                msg = resp.choices[0].message
                self.messages.append(msg.model_dump(exclude_none=True))

                if msg.tool_calls:
                    for call in msg.tool_calls:
                        fn = call.function.name
                        try:
                            args = json.loads(call.function.arguments or "{}")
                            if fn == "write_file":
                                desc = f"Scrittura file: {args.get('rel_path', '')}"
                                out = write_file(**args)
                            elif fn == "read_file":
                                desc = f"Lettura file: {args.get('rel_path', '')}"
                                out = read_file(**args)
                            elif fn == "list_files":
                                desc = f"Controllo cartella: {args.get('sub_dir', '/')}"
                                out = list_files(**args)
                            elif fn == "run_godot_script":
                                desc = f"Esecuzione builder Godot: {args.get('script_res_path', '')}"
                                out = run_godot_script(**args)
                            elif fn == "verify_godot_project":
                                desc = f"Verifica progetto Godot: {args.get('project_rel_dir', '')}"
                                out = verify_godot_project(**args)
                            elif fn == "run_freecad":
                                desc = f"Avvio FreeCAD: {args.get('script_rel_path', '')}"
                                out = run_freecad(**args)
                            else:
                                desc = f"Tool sconosciuto: {fn}"
                                out = f"Unknown tool: {fn}"
                        except Exception as tool_error:
                            desc = f"Errore tool: {fn}"
                            out = f"Tool {fn} fallito: {type(tool_error).__name__}: {tool_error}"

                        self.push_activity(f"[TOOL] {desc}")
                        self.append_chat("SYSTEM", f"⚙️ {desc}", persist=True)
                        tool_content = self._shorten_tool_output(
                            str(out), MAX_TOOL_OUTPUT_CHARS
                        )
                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_content,
                        })

                    self.save_current_chat()
                else:
                    self.push_activity("✓ Completato!")
                    self.append_chat("AI", msg.content or "Fatto!", persist=True)
                    break
            else:
                self.append_chat(
                    "SYSTEM",
                    f"Raggiunto il limite di {MAX_AGENT_STEPS} passaggi autonomi. Puoi chiedere di continuare.",
                    persist=True,
                )
        except Exception as e:
            self.push_activity(f"[ERRORE] {str(e)[:70]}")
            self.append_chat("SYSTEM", f"❌ Errore: {type(e).__name__}: {e}", persist=True)
        finally:
            self.stop_thinking_animation()
            self.is_generating = False
            self.after(
                0,
                lambda: (
                    self.send_btn.configure(state="normal" if self.server_ready else "disabled"),
                    self.new_chat_btn.configure(state="normal"),
                ),
            )

    def on_close(self):
        if self.server_process and self.server_process.poll() is None:
            self.server_process.terminate()
        self.destroy()


if __name__ == "__main__":
    AutonomousChatApp().mainloop()