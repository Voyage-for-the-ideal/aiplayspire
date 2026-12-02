package aiplayspire.offline;

import basemod.ReflectionHacks;
import com.google.gson.JsonObject;
import com.megacrit.cardcrawl.actions.AbstractGameAction;
import com.megacrit.cardcrawl.actions.GameActionManager;
import com.megacrit.cardcrawl.actions.common.DrawCardAction;
import com.megacrit.cardcrawl.actions.common.GainBlockAction;
import com.megacrit.cardcrawl.actions.unique.ArmamentsAction;
import com.megacrit.cardcrawl.actions.unique.DualWieldAction;
import com.megacrit.cardcrawl.actions.unique.ForethoughtAction;
import com.megacrit.cardcrawl.cards.AbstractCard;
import com.megacrit.cardcrawl.characters.AbstractPlayer;
import com.megacrit.cardcrawl.core.Settings;
import com.megacrit.cardcrawl.dungeons.AbstractDungeon;
import com.megacrit.cardcrawl.helpers.CardLibrary;
import savestate.SaveState;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.util.List;

/** Test-only round trip in the real game with the candidate SaveStateMod. */
final class CardIndexSmoke {
    private CardIndexSmoke() {}

    private static void check(boolean value, String reason) {
        if (!value) throw new IllegalStateException(reason);
    }

    private static List<AbstractCard> heldCards(AbstractGameAction action) {
        if (action instanceof DualWieldAction)
            return ReflectionHacks.getPrivate(action, DualWieldAction.class, "cannotDuplicate");
        if (action instanceof ArmamentsAction)
            return ReflectionHacks.getPrivate(action, ArmamentsAction.class, "cannotUpgrade");
        return AbstractDungeon.handCardSelectScreen.selectedCards.group;
    }

    static void run(String mode) throws Exception {
        Path trace = Paths.get(System.getProperty("battleai.trace"));
        JsonObject record = new JsonObject();
        record.addProperty("case", mode);
        try {
            AbstractPlayer player = AbstractDungeon.player;
            GameActionManager manager = AbstractDungeon.actionManager;
            AbstractCard retained = CardLibrary.getCard("Strike_R").makeCopy();
            AbstractCard other = CardLibrary.getCard("Bash").makeCopy();
            AbstractCard detached = CardLibrary.getCard("Defend_R").makeCopy();
            if (mode.equals("armaments")) detached.upgrade();
            player.hand.clear();
            player.hand.addToTop(retained);
            player.hand.addToTop(other);
            player.hand.addToTop(detached);
            manager.actions.clear();
            manager.addToBottom(new GainBlockAction(player, player, 1));
            manager.currentAction = mode.equals("dual-wield") ? new DualWieldAction(player, 1)
                    : mode.equals("armaments") ? new ArmamentsAction(false) : new ForethoughtAction(true);
            ReflectionHacks.setPrivate(manager.currentAction, AbstractGameAction.class, "duration", Settings.ACTION_DUR_FAST);
            manager.currentAction.update();
            check(AbstractDungeon.isScreenUp && AbstractDungeon.screen == AbstractDungeon.CurrentScreen.HAND_SELECT,
                    "The vanilla action did not open the hand picker");
            if (mode.equals("hand")) {
                player.hand.removeCard(detached);
                AbstractDungeon.handCardSelectScreen.selectedCards.addToTop(detached);
                AbstractDungeon.handCardSelectScreen.numSelected = 1;
            }
            check(!player.hand.group.contains(detached) && heldCards(manager.currentAction).get(0) == detached,
                    "Fixture card was not detached as expected");

            manager.cardsPlayedThisTurn.clear();
            manager.cardsPlayedThisTurn.add(retained);
            manager.cardsPlayedThisTurn.add(detached);
            manager.cardsPlayedThisCombat.clear();
            manager.cardsPlayedThisCombat.add(detached);
            DrawCardAction.drawnCards.clear();
            DrawCardAction.drawnCards.add(detached);

            JsonObject snapshot = new SaveState().jsonEncode();
            Files.write(trace.resolveSibling("card-index-start.json"),
                    snapshot.toString().getBytes(StandardCharsets.UTF_8));
            check(snapshot.getAsJsonArray("cards_played_this_turn").size() == 2,
                    "A live card was serialized as a detached copy rather than an index");
            new SaveState(snapshot).loadState();
            AbstractCard restored = heldCards(manager.currentAction).get(0);
            check(restored.uuid.equals(detached.uuid), "Wrong card restored");
            check(manager.cardsPlayedThisTurn.get(1) == restored
                    && manager.cardsPlayedThisCombat.get(0) == restored
                    && DrawCardAction.drawnCards.get(0) == restored, "Restored history lost card identity");
            AbstractCard restoredRetained = manager.cardsPlayedThisTurn.get(0);
            check(restoredRetained.uuid.equals(retained.uuid)
                    && AbstractDungeon.player.hand.group.stream().anyMatch(card -> card == restoredRetained),
                    "Existing hand card index changed");
            record.addProperty("kind", "card_index_verified");
        } catch (Exception | LinkageError error) {
            error.printStackTrace();
            record.addProperty("kind", "error");
            record.addProperty("error", error.toString());
        }
        Files.write(trace, (record.toString() + "\n").getBytes(StandardCharsets.UTF_8),
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }
}
