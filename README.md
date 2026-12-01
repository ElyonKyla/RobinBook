# Robin Book

Robin Book is a Python command-line tool and private Telegram bot for finding books by title or author on Epublibre and Lectulandia. Choose a result to download and validate the EPUB. When you use Telegram, the bot sends the file to your chat.

## Windows setup

You need Python 3.12, uv, and Brave. Run these commands from the repository root in PowerShell.

~~~powershell
uv venv --python 3.12
uv pip sync requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
~~~

## Command-line usage

~~~powershell
.\.venv\Scripts\python.exe .\descargar_epub.py --destino .\descargas
~~~

Enter a book title or an author's name, then select a result by number.

## Telegram bot

Enter your BotFather token at the hidden PowerShell prompt. The token is stored in the environment for the current PowerShell session.

~~~powershell
$env:ROBIN_BOOK_BOT_TOKEN = [Net.NetworkCredential]::new('', (Read-Host 'Bot token' -AsSecureString)).Password
~~~

If you need to find your Telegram user ID, start the bot in identification mode and send /start in its private chat. Press Ctrl+C in PowerShell after the bot replies with your ID.

~~~powershell
.\.venv\Scripts\python.exe .\robin_book_bot.py --identificar
~~~

Start the bot with your user ID. The bot only responds to the configured user in a private chat. Keep PowerShell open while the bot is running.

~~~powershell
$env:ROBIN_BOOK_USUARIO = Read-Host 'Your Telegram user ID'
.\.venv\Scripts\python.exe .\robin_book_bot.py --destino .\descargas
~~~

Send a book title or an author's name as a regular message. Reply with the result number to get the EPUB or with 0 to cancel. Only download files you have permission to access.


~~~
