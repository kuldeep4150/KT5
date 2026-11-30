/* Everything that belongs to one signed-in user, cleared on sign-out so the next
 * person on this page sees nothing of it (and doesn't inherit one-click trading). */
import { useJournal } from "./journal";
import { useSession } from "./me";
import { useNotices } from "./notices";
import { useTrading } from "./trading";
import { useUi } from "./ui";

export function resetSession() {
  useTrading.getState().reset();
  useUi.getState().reset();
  useNotices.getState().reset();
  useJournal.getState().clear();
  useSession.getState().setMe(null);
}
