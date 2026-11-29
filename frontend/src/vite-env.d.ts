/// <reference types="vite/client" />

// Injected by Vite `define` in vite.config.js: the app version comes from
// the repo-root VERSION file, the channel from the build's git branch
// (or VITE_APP_CHANNEL); it is "" when unknown.
declare const __APP_VERSION__: string;
declare const __APP_CHANNEL__: string;

// App-specific window events. The chat/connection events are dispatched
// (in Layout) and consumed (in Chat/Sidebar) as plain CustomEvents whose
// detail shape is read defensively by the handlers, and
// "beforeinstallprompt" is the non-standard PWA install event.
interface BeforeInstallPromptEvent extends Event {
  prompt: () => void;
  userChoice: Promise<unknown>;
}

interface WindowEventMap {
  beforeinstallprompt: BeforeInstallPromptEvent;
  "mohaseb:chat-unread": CustomEvent;
  "mohaseb:chat-message": CustomEvent;
  "mohaseb:chat-deleted": CustomEvent;
  "mohaseb:chat-connection": CustomEvent;
}
