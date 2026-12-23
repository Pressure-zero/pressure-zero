PRESSURE ZERO {VERSION}
=======================

Study your own manuals: search them, read them beside the original pages, and — if you want — ask an AI
questions that are answered only from your documents, with every reference opening the page it came from.

⚠  A STUDY AID — NOT AN OPERATIONAL DOCUMENT
   Pressure Zero helps you learn and look things up. It can be wrong: text taken from PDFs can lose table layouts,
   and AI answers can misread a passage. Always use your company's current, approved documents in operation.


GETTING STARTED
---------------
1. Start Pressure Zero (Start menu, or the desktop shortcut if you chose one).
   The first time, Windows may say "Windows protected your PC / unknown publisher" — the program is free and not
   code-signed. Click "More info" → "Run anyway".
2. A short introduction opens. Then add your PDF manuals (drag them onto the Documents tab, or "+ Add PDFs").
   Each one is read, split into its sections and indexed on your computer. Large manuals take a few minutes.
3. Search straight away — "Search only" is free and needs no account. For written answers with references, add an
   API key from an AI provider in Settings (⚙). Optional.

New revision of a manual? Add the new PDF and answer "new revision of …". The old revision is kept (searchable on
request) and "What changed" shows the differences. Scanned PDFs (pictures of pages, no text) cannot be searched yet.


WHERE YOUR DATA IS
------------------
Your documents, the search index, your question history and settings live in ONE folder:
    %LOCALAPPDATA%\Pressure Zero          (for example C:\Users\<you>\AppData\Local\Pressure Zero)
You can move it anywhere (Documents tab → "Change…"): the app copies everything, checks it, then switches; the old
folder is left for you to delete. A OneDrive/Dropbox or network folder works on ONE computer — the index is a
database and can be damaged if two computers use it at the same time.

The program itself is in %LOCALAPPDATA%\Programs\Pressure Zero and holds no data.


PRIVACY — WHAT LEAVES YOUR COMPUTER
-----------------------------------
• Nothing, while you search, read or add documents. Everything is done on your computer.
• When you ask an AI a question: that question and the manual passages needed to answer it are sent to the AI
  provider YOU chose (Anthropic, OpenAI, Google or xAI), under your own account and that provider's terms.
  Nothing else is sent: not your documents, not your history.
• API keys are stored in Windows Credential Manager, never in files, and are sent only to their own provider.
• Voice input (the microphone button) is turned into text on your computer; the audio never leaves it. The speech
  model (about 485 MB) is downloaded once, the first time you use the microphone.
• Pressure Zero does not collect anything, has no account, no tracking and no advertising.


AI ANSWERS AND COST
-------------------
You pay the AI provider directly for what you use — typically a fraction of a cent to a few cents per question.
Set a monthly budget (button at the top): when it is reached, the app stops asking the AI and gives search results
instead. Prices per model can be checked and changed in Settings (⚙).
Every quote in an answer is checked against the manual before it is shown; a quote that cannot be found is marked
"⚠ not found in the manual".
Tested with a real key so far: Claude (Anthropic) only. ChatGPT, Gemini and Grok are built to the providers' published
interfaces and tested against simulations — they may need fixing when first used.


UNINSTALLING
------------
Settings → Apps → Pressure Zero → Uninstall. This removes the program only. Your documents, index, history and
settings stay in your data folder (see above) — delete that folder yourself if you no longer need it. API keys stay
in Windows Credential Manager (entries named "Pressure Zero") until you remove them in Settings (⚙) or there.


LICENCE AND SOURCE CODE
-----------------------
Copyright (C) 2026 The Pressure Zero Authors

Pressure Zero is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General
Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option)
any later version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See LICENSE.txt for the full licence.

The complete source code of this version is included: PressureZero-{VERSION}-source.zip in the program folder.
Pressure Zero includes software from other projects, each under its own licence — see THIRD_PARTY_NOTICES.txt.


BUILDING FROM SOURCE
--------------------
Windows 10/11 with git, uv (https://docs.astral.sh/uv/) and, for the installer, Inno Setup 6. In a git checkout:
    uv run python pz_build/build.py
This makes a clean export of the source, a build environment with the exact package versions in uv.lock, downloads
the search model (pinned version, checksum-verified), builds the program with PyInstaller, scans it, and compiles the
installer (build\installer). Running from source without building:  uv run python -m manuals.desktop
