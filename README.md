# Ship Squad – website + multiplayer server

This folder is the whole public game: the website (the `public` folder) and the server that lets players
play together with a room code – no account needed.

## Run it on your computer
```
npm install
npm start
```
Open http://localhost:8080 – two browsers / two phones on the same Wi-Fi can play together.

## Put it on the internet (Render – free)
1. Upload this folder to a new GitHub repository.
2. On render.com: **New → Web Service** → choose the repository.
3. Build command: `npm install` · Start command: `npm start` · Instance type: Free.
4. After a minute you get an address like `https://ship-squad.onrender.com` – that is the game.
   Send it to anyone: PLAY TOGETHER → CREATE ROOM → send the link.

Note: on the free plan the server sleeps after 15 minutes with no players; the first visit then takes about a minute to wake it.
A paid plan (about $7 a month) keeps it awake.

## The phone app (Capacitor)
In `public/config.js` set:
```
window.SHIP_SQUAD_SERVER = 'wss://ship-squad.onrender.com';
window.SHIP_SQUAD_SITE   = 'https://ship-squad.onrender.com/';
```
Then the app connects to the same server, and invite links from the app open the website.

## Updating the game
After changing `public/index.html`, bump `CACHE` in `public/sw.js` (ship-squad-v60 → v61) so players get the new version.
