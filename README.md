# Robin Book

Robin Book started with a simple idea. I wanted to type a book title or an author's name on my phone and get the EPUB in the same Telegram chat. I built a Python backend that searches two book catalogs, lets me pick a result, and checks the file before sending it. The same backend also runs from a Windows terminal.

## What I built

- **Search that handles messy input.** The same field accepts titles and author names. It normalizes case, accents, and spacing, and removes duplicate titles when combining author results across catalogs.
- **A download pipeline that checks the file.** Playwright handles the browser steps for each source. Downloads go into a temporary directory, where Python checks the ZIP integrity, EPUB metadata, and the declared book package. The file moves into the download folder only after those checks pass.
- **A Telegram interface that reuses the backend.** The bot handles messages, numbered selections, and file delivery through the Telegram Bot API. It responds only to the configured Telegram user in a private chat. Search and download behavior live in the same module the CLI uses.

## How the code is organized

- [descargar_epub.py](descargar_epub.py) contains the catalog search, source-specific download flows, and EPUB validation.
- [robin_book_bot.py](robin_book_bot.py) receives Telegram updates and turns a chat message into a backend call.

Keeping Telegram separate from search and downloads let me test the web flows from the terminal while keeping the chat experience to two messages.

**Built with Python 3.12, Playwright, and the Telegram Bot API.**

Send a book title or an author's name as a regular message. Reply with the result number to get the EPUB or with 0 to cancel. Only download files you have permission to access.


~~~
