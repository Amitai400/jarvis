/* Ship Squad settings.
   SHIP_SQUAD_SERVER: the multiplayer server address, starting with wss://
     Leave it empty when the game is served by ship-squad-server itself (it then connects to the same site),
     and inside Claude (there the game uses Claude's own rooms).
     Set it for the phone app, or if the website is hosted somewhere else, e.g. 'wss://ship-squad.onrender.com'
   SHIP_SQUAD_SITE: your public website address, e.g. 'https://ship-squad.onrender.com/'.
     Invite links sent from the phone app point there. */
window.SHIP_SQUAD_SERVER = window.SHIP_SQUAD_SERVER || '';
window.SHIP_SQUAD_SITE = window.SHIP_SQUAD_SITE || '';
