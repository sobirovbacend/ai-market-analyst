# O'rnatish va ishlatish

Dastur raqobatchilarning **ochiq Telegram kanallarini** kuniga uch marta o'qiydi, mahsulot va narxlarni
ajratib oladi, sizning narxingiz bilan solishtiradi va qancha qo'yish kerakligini tavsiya qiladi.
U sizning kompyuteringizda ishlaydi: sayt http://localhost:8000 da ochiladi, xabarlar Telegram botingizga keladi.

Buyruqlar Windows PowerShell uchun. Ularni birma-bir, tartib bilan bajaring.

## 1. Nimalar kerak

- Windows 10 yoki 11 va internet.
- O'z Telegram akkauntingiz.
- Claude'ning pullik obunasi (Pro yoki Max). Dastur e'lon matnlarini Claude yordamida o'qiydi.

Dasturlarni o'rnating:

```powershell
winget install --id Python.Python.3.12 -e
winget install --id Git.Git -e
irm https://claude.ai/install.ps1 | iex
```

Keyin **PowerShell oynasini yopib, yangisini oching**, aks holda yangi dasturlar topilmaydi.

## 2. Loyihani yuklab olish

```powershell
cd $env:USERPROFILE\Desktop
git clone https://github.com/sobirovbacend/ai-market-analyst.git
cd ai-market-analyst
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Oxirgi buyruq bir necha daqiqa olishi mumkin.

## 3. O'z kalitlaringizni olish

Har kim **o'z** kalitlarini ishlatadi. Boshqa odamning kaliti, tokeni yoki sessiyasini olmang va o'zingiznikini bermang.

| `.env` dagi nomi | Qayerdan olinadi |
|---|---|
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | https://my.telegram.org saytiga raqamingiz bilan kiring → **API development tools** → yangi ilova yarating |
| `BOT_TOKEN` | Telegram'da @BotFather → `/newbot` → bergan tokeni. Albatta yangi bot oching |
| `OWNER_ID` | Telegram'da @userinfobot ga yozing, u raqamli ID ni beradi |
| `CLAUDE_CODE_OAUTH_TOKEN` | pastdagi buyruq. Terminalga chiqqan `sk-ant-oat01-...` bilan boshlanadigan token (brauzerdagi kod emas) |

```powershell
& "$env:USERPROFILE\.local\bin\claude.exe" setup-token
```

Sozlama faylini yarating, oching va qiymatlarni yozib saqlang:

```powershell
Copy-Item .env.example .env
notepad .env
```

Har bir qiymat `=` belgisidan keyin, **bitta qatorda**, bo'shliqsiz va qo'shtirnoqsiz yoziladi. Qolgan sozlamalarga
tegmasangiz ham bo'ladi.

## 4. Birinchi marta ishga tushirish

Telegram'ga kirish. Raqam, Telegram yuborgan kod va bo'lsa 2FA parol so'raladi. Kodni hech kimga bermang:

```powershell
.\.venv\Scripts\python -m analyst login
```

Sayt uchun parol o'ylab toping (login: `admin`):

```powershell
.\.venv\Scripts\python -m analyst set-password
```

Hammasi to'g'riligini tekshirish. Xato bo'lsa, qaysi qiymat noto'g'riligi yoziladi:

```powershell
.\.venv\Scripts\python -m analyst check
```

Botingizni Telegram'da ochib **Start** ni bosing, keyin dasturni yoqing:

```powershell
.\.venv\Scripts\python -m analyst run
```

Brauzerda http://localhost:8000 ni oching. Terminal oynasi ochiq turishi kerak. To'xtatish: **Ctrl+C**.

## 5. Ishlatish

1. **Mahsulotlarim**: o'z mahsulotlaringizni narxi, xotirasi, holati va tannarxi bilan kiriting yoki Excel fayl yuklang.
   Sinash uchun tayyor fayl bor: `samples/test-products.xlsx`.
2. **Raqobatchilar → Kanallar**: raqobatchilarning ochiq kanallarini qo'shing. Narxini matnda yozadigan kanallarni tanlang,
   kamida 2–3 ta. Mahsulotlarni kanaldan dasturning o'zi topadi.
3. **Tasdiqlash**: dastur topgan juftlik haqiqatan bir xil mahsulotmi, shuni tasdiqlang. Tasdiqlanmagan narx solishtirilmaydi.
4. **Narxlar**: raqobatchilar narxi, sizniki va tavsiya. Tugma narxni faqat shu dasturda o'zgartiradi, do'kon va
   kanalingizda o'zingiz almashtirasiz.
5. **Hisobotlar → Analitika**: grafiklar.

Kanallar har kuni 08:30, 14:00 va 20:00 da tekshiriladi. O'sha paytda kompyuter o'chiq bo'lsa, tekshiruv dastur yoqilganda bajariladi.

## 6. Keyingi safar

Yoqish:

```powershell
cd $env:USERPROFILE\Desktop\ai-market-analyst
.\.venv\Scripts\python -m analyst run
```

Yangi versiyani olish (avval dasturni Ctrl+C bilan to'xtating). Ma'lumotlaringiz va `.env` saqlanib qoladi:

```powershell
git pull
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Kompyuter yonganda o'zi ishga tushishi uchun:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
```

Bekor qilish: xuddi shu buyruq, faqat `uninstall-autostart.ps1` bilan.

## Muammo chiqsa

| Muammo | Yechim |
|---|---|
| `py` yoki `git` topilmadi | PowerShell oynasini yopib, yangisini oching. Bo'lmasa, 1-bosqichni takrorlang |
| `BOT_TOKEN` xatosi | Token to'liq va bitta qatorda ekanini tekshiring: `123456:ABC...` |
| `telegram_session` xatosi | `login` buyrug'ini qaytadan bajaring |
| Claude xatosi | `setup-token` ni qaytadan bajarib, yangi tokenni `.env` ga qo'ying |
| 8000-port band | `.env` da `WEB_PORT=8001` qiling va http://localhost:8001 ni oching |
| Parol esdan chiqdi | `set-password` ni qaytadan bajaring |
| my.telegram.org `ERROR` beradi | VPN'ni o'chiring, boshqa brauzer yoki telefon internetidan urinib ko'ring |

## Xavfsizlik

`.env` fayli va `data` papkasi sizning shaxsiy ma'lumotingiz. `data/reader.session` Telegram akkauntingizga **to'liq kirish**
beradi. Ularni hech kimga yubormang va internetga qo'ymang. Git ularni o'zi chetlab o'tadi.

Texnik tafsilotlar: [README.md](README.md)
