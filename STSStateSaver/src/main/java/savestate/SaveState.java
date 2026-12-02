package savestate;

import basemod.ReflectionHacks;
import com.evacipated.cardcrawl.modthespire.lib.SpireInsertPatch;
import com.evacipated.cardcrawl.modthespire.lib.SpirePatch;
import com.evacipated.cardcrawl.modthespire.lib.SpirePrefixPatch;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.megacrit.cardcrawl.actions.AbstractGameAction;
import com.megacrit.cardcrawl.actions.GameActionManager;
import com.megacrit.cardcrawl.actions.common.DrawCardAction;
import com.megacrit.cardcrawl.actions.unique.AddCardToDeckAction;
import com.megacrit.cardcrawl.actions.unique.ArmamentsAction;
import com.megacrit.cardcrawl.actions.unique.DualWieldAction;
import com.megacrit.cardcrawl.actions.watcher.LessonLearnedAction;
import com.megacrit.cardcrawl.cards.AbstractCard;
import com.megacrit.cardcrawl.characters.AbstractPlayer;
import com.megacrit.cardcrawl.core.CardCrawlGame;
import com.megacrit.cardcrawl.core.Settings;
import com.megacrit.cardcrawl.dungeons.AbstractDungeon;
import com.megacrit.cardcrawl.dungeons.Exordium;
import com.megacrit.cardcrawl.monsters.AbstractMonster;
import com.megacrit.cardcrawl.powers.TheBombPower;
import com.megacrit.cardcrawl.rooms.EmptyRoom;
import com.megacrit.cardcrawl.screens.select.GridCardSelectScreen;
import savestate.selectscreen.CardRewardScreenState;
import savestate.selectscreen.GridCardSelectScreenState;
import savestate.selectscreen.HandSelectScreenState;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

import static savestate.SaveStateMod.addRuntime;
import static savestate.SaveStateMod.shouldGoFast;

public class SaveState {
    public int getTotalDiscardedThisTurn() { return totalDiscardedThisTurn; }

    private final boolean isScreenUp;
    public int floorNum;
    public int turn;
    private final int totalDiscardedThisTurn;


    private final ArrayList<Integer> cardsPlayedThisTurn;
    private final ArrayList<CardStateContainer> cardsPlayedThisCombat;
    private final ArrayList<CardStateContainer> gridSelectedCards;
    private final ArrayList<CardStateContainer> drawnCards;

    // Load cards from scratch if necessary, ideally they'll be released elsewhere
    private final ArrayList<CardState> cardsPlayedThisTurnBackup;

    AbstractDungeon.CurrentScreen screen;
    AbstractDungeon.CurrentScreen previousScreen;

    public PlayerState playerState;
    private HandSelectScreenState handSelectScreenState = null;
    private GridCardSelectScreenState gridCardSelectScreenState = null;
    private CardRewardScreenState cardRewardScreenState = null;
    public RngState rngState;
    private final int ascensionLevel;
    private final int mantraGained;
    public final int lessonLearnedCount;
    public final int parasiteCount;

    private final String lastCombatMetricKey;

    private boolean endTurnQueued;
    private boolean isEndingTurn;

    public MapRoomNodeState curMapNodeState;

    public HashMap<String, StateElement> additionalElements = new HashMap<>();

    // GridCardSelectScreen retains this value after closing, so it is only state while GRID is active.
    private int gridCardSelectAmount = 0;

    private final int bombIdOffset;

    public SaveState() {
        if (AbstractDungeon.isScreenUp) {
            if (AbstractDungeon.screen == AbstractDungeon.CurrentScreen.HAND_SELECT) {
                handSelectScreenState = new HandSelectScreenState();
            }

            if (AbstractDungeon.screen == AbstractDungeon.CurrentScreen.GRID) {
                gridCardSelectScreenState = new GridCardSelectScreenState();
            }

            if (AbstractDungeon.screen == AbstractDungeon.CurrentScreen.CARD_REWARD) {
                cardRewardScreenState = new CardRewardScreenState();
            }
        }

        this.curMapNodeState = new MapRoomNodeState(AbstractDungeon.currMapNode);
        this.playerState = new PlayerState(AbstractDungeon.player);
        this.screen = AbstractDungeon.screen;
        this.previousScreen = AbstractDungeon.previousScreen;
        this.rngState = new RngState();
        this.floorNum = AbstractDungeon.floorNum;
        this.turn = GameActionManager.turn;
        this.isScreenUp = AbstractDungeon.isScreenUp;
        this.ascensionLevel = AbstractDungeon.ascensionLevel;
        this.totalDiscardedThisTurn = GameActionManager.totalDiscardedThisTurn;
        this.mantraGained = AbstractDungeon.actionManager.mantraGained;

        AbstractPlayer player = AbstractDungeon.player;
        ArrayList<AbstractCard> allCards = getAllCards(player);
        IdentityHashMap<AbstractCard, Integer> cardIndices = identityIndexMap(allCards);

        this.cardsPlayedThisTurn = new ArrayList<>();
        this.cardsPlayedThisTurnBackup = new ArrayList<>();

        for (AbstractCard abstractCard : AbstractDungeon.actionManager.cardsPlayedThisTurn) {
            Integer index = cardIndices.get(abstractCard);
            if (index == null) {
                // Powers don't have indeces
                this.cardsPlayedThisTurnBackup.add(CardState.forCard(abstractCard));
            } else {
                this.cardsPlayedThisTurn.add(index);
            }
        }

        this.cardsPlayedThisCombat = new ArrayList<>();
        this.lessonLearnedCount = CountLessonLearnedHitsPatch.count;
        this.parasiteCount = CountParasitesPatch.count;

        for (AbstractCard abstractCard : AbstractDungeon.actionManager.cardsPlayedThisCombat) {
            this.cardsPlayedThisCombat
                    .add(CardStateContainer.forCard(abstractCard, cardIndices));
        }

        this.gridSelectedCards = new ArrayList<>();

        for (AbstractCard selectedCard : AbstractDungeon.gridSelectScreen.selectedCards) {
            this.gridSelectedCards
                    .add(CardStateContainer.forCard(selectedCard, cardIndices));
        }

        this.drawnCards = new ArrayList<>();
        this.bombIdOffset = ReflectionHacks.getPrivateStatic(TheBombPower.class, "bombIdOffset");

        this.endTurnQueued = AbstractDungeon.player.endTurnQueued;
        this.isEndingTurn = AbstractDungeon.player.isEndingTurn;

        for (AbstractCard card : DrawCardAction.drawnCards) {
            this.drawnCards.add(CardStateContainer.forCard(card, cardIndices));
        }
        if (this.isScreenUp && this.screen == AbstractDungeon.CurrentScreen.GRID) {
            this.gridCardSelectAmount = ReflectionHacks
                    .getPrivate(AbstractDungeon.gridSelectScreen, GridCardSelectScreen.class, "cardSelectAmount");
        }

        for (Map.Entry<String, StateElement.ElementFactories> entry : StateFactories.elementFactories
                .entrySet()) {
            final String key = entry.getKey();
            final StateElement.ElementFactories value = entry.getValue();
            additionalElements.put(key, value.factory.get());
        }

        this.lastCombatMetricKey = AbstractDungeon.lastCombatMetricKey;
    }

    public SaveState(String jsonString) {
        JsonObject parsed = new JsonParser().parse(jsonString).getAsJsonObject();

        this.floorNum = parsed.get("floor_num").getAsInt();
        this.turn = parsed.get("turn").getAsInt();
        this.mantraGained = parsed.get("mantra_gained").getAsInt();

        this.screen = AbstractDungeon.CurrentScreen
                .valueOf(parsed.get("screen_name").getAsString());
        JsonElement previousScreenName = parsed.get("previous_screen_name");
        this.previousScreen = previousScreenName.isJsonNull() ? null : AbstractDungeon.CurrentScreen
                .valueOf(previousScreenName.getAsString());

        this.playerState = new PlayerState(parsed.get("player_state").getAsString());
        this.rngState = new RngState(parsed.get("rng_state").getAsString(), floorNum);

        this.curMapNodeState = new MapRoomNodeState(parsed.get("cur_map_node_state").getAsString());
        this.isScreenUp = parsed.get("is_screen_up").getAsBoolean();
        this.ascensionLevel = parsed.get("ascension_level").getAsInt();
        this.bombIdOffset = parsed.get("bomb_id_offset").getAsInt();
        this.totalDiscardedThisTurn = parsed.get("total_discarded_this_turn").getAsInt();
        this.lastCombatMetricKey = getOptionalString(parsed, "lastCombatMetricKey",
                getOptionalString(parsed, "AbstractDungeon.lastCombatMetricKey", "2 Louse"));

        // start counting from the json start
        this.lessonLearnedCount = getOptionalInt(parsed, "lesson_learned_count", 0);
        this.parasiteCount = getOptionalInt(parsed, "parasite_count", 0);

        JsonObject handSelectJson = getOptionalObject(parsed, "hand_select_screen_state");
        this.handSelectScreenState = handSelectJson == null ? null : new HandSelectScreenState(handSelectJson);
        JsonObject gridSelectJson = getOptionalObject(parsed, "grid_card_select_screen_state");
        this.gridCardSelectScreenState = gridSelectJson == null ? null : new GridCardSelectScreenState(gridSelectJson);
        JsonObject cardRewardJson = getOptionalObject(parsed, "card_reward_screen_state");
        this.cardRewardScreenState = cardRewardJson == null ? null : new CardRewardScreenState(cardRewardJson);
        this.cardsPlayedThisTurn = intListFromJson(parsed, "cards_played_this_turn");
        this.cardsPlayedThisTurnBackup = cardStateListFromJson(parsed, "cards_played_this_turn_backup");
        this.cardsPlayedThisCombat = cardStateContainerListFromJson(parsed, "cards_played_this_combat");
        this.gridSelectedCards = cardStateContainerListFromJson(parsed, "grid_selected_cards");
        this.drawnCards = cardStateContainerListFromJson(parsed, "drawn_cards");
        this.endTurnQueued = getOptionalBoolean(parsed, "end_turn_queued", false);
        this.isEndingTurn = getOptionalBoolean(parsed, "is_ending_turn", false);
        this.gridCardSelectAmount = this.isScreenUp && this.screen == AbstractDungeon.CurrentScreen.GRID
                ? getOptionalInt(parsed, "grid_card_select_amount", 0)
                : 0;

        for (Map.Entry<String, StateElement.ElementFactories> entry : StateFactories.elementFactories
                .entrySet()) {
            String key = entry.getKey();
            StateElement.ElementFactories value = entry.getValue();
            additionalElements.put(key, value.jsonFactory
                    .apply(parsed.get(key).getAsString()));
        }
    }

    public SaveState(JsonObject saveStateObject) {
        this.floorNum = saveStateObject.get("floor_num").getAsInt();
        this.turn = saveStateObject.get("turn").getAsInt();
        this.mantraGained = saveStateObject.get("mantra_gained").getAsInt();

        this.screen = AbstractDungeon.CurrentScreen
                .valueOf(saveStateObject.get("screen_name").getAsString());
        JsonElement previousScreenName = saveStateObject.get("previous_screen_name");
        this.previousScreen = previousScreenName.isJsonNull() ? null : AbstractDungeon.CurrentScreen
                .valueOf(previousScreenName.getAsString());

        this.playerState = new PlayerState(saveStateObject.get("player_state").getAsJsonObject());
        this.rngState = new RngState(saveStateObject.get("rng_state").getAsJsonObject(), floorNum);

        this.curMapNodeState = new MapRoomNodeState(saveStateObject.get("cur_map_node_state")
                                                                   .getAsJsonObject());
        this.isScreenUp = saveStateObject.get("is_screen_up").getAsBoolean();
        this.ascensionLevel = saveStateObject.get("ascension_level").getAsInt();
        this.bombIdOffset = saveStateObject.get("bomb_id_offset").getAsInt();
        this.totalDiscardedThisTurn = saveStateObject.get("total_discarded_this_turn").getAsInt();

        // start counting from the json start
        this.lessonLearnedCount = getOptionalInt(saveStateObject, "lesson_learned_count", 0);
        this.parasiteCount = getOptionalInt(saveStateObject, "parasite_count", 0);

        JsonObject handSelectJson = getOptionalObject(saveStateObject, "hand_select_screen_state");
        this.handSelectScreenState = handSelectJson == null ? null : new HandSelectScreenState(handSelectJson);
        JsonObject gridSelectJson = getOptionalObject(saveStateObject, "grid_card_select_screen_state");
        this.gridCardSelectScreenState = gridSelectJson == null ? null : new GridCardSelectScreenState(gridSelectJson);
        JsonObject cardRewardJson = getOptionalObject(saveStateObject, "card_reward_screen_state");
        this.cardRewardScreenState = cardRewardJson == null ? null : new CardRewardScreenState(cardRewardJson);
        this.cardsPlayedThisTurn = intListFromJson(saveStateObject, "cards_played_this_turn");
        this.cardsPlayedThisTurnBackup = cardStateListFromJson(saveStateObject, "cards_played_this_turn_backup");
        this.cardsPlayedThisCombat = cardStateContainerListFromJson(saveStateObject, "cards_played_this_combat");
        this.gridSelectedCards = cardStateContainerListFromJson(saveStateObject, "grid_selected_cards");
        this.drawnCards = cardStateContainerListFromJson(saveStateObject, "drawn_cards");
        this.endTurnQueued = getOptionalBoolean(saveStateObject, "end_turn_queued", false);
        this.isEndingTurn = getOptionalBoolean(saveStateObject, "is_ending_turn", false);
        this.gridCardSelectAmount = this.isScreenUp && this.screen == AbstractDungeon.CurrentScreen.GRID
                ? getOptionalInt(saveStateObject, "grid_card_select_amount", 0)
                : 0;

        for (Map.Entry<String, StateElement.ElementFactories> entry : StateFactories.elementFactories
                .entrySet()) {
            String key = entry.getKey();
            StateElement.ElementFactories value = entry.getValue();
            additionalElements.put(key, value.jsonObjectFactory
                    .apply(saveStateObject.get(key).getAsJsonObject()));
        }

        // Legacy save states may be null, leave it blank if need be
        this.lastCombatMetricKey = saveStateObject.has("lastCombatMetricKey") ? saveStateObject
                .get("lastCombatMetricKey")
                .getAsString() : "2 Louse";
    }

    public void initPlayerAndCardPool() {
        playerState.initPlayerAndCardPool();
    }

    public void loadState() {

        long startLoad = System.nanoTime();
        long phaseStart = startLoad;

        // TODO: this is being cleared to prevent grid rewards from going back to a bad state,
        // the combat reward state might need to be set properly if I want to export savestate mod
        // as a fully functional state saver/recaller
        AbstractDungeon.combatRewardScreen.rewards.clear();

        if (AbstractDungeon.screen == AbstractDungeon.CurrentScreen.COMBAT_REWARD) {
            AbstractDungeon.closeCurrentScreen();
        }

        AbstractDungeon.actionManager.currentAction = null;
        AbstractDungeon.actionManager.actions.clear();

        AbstractDungeon.ascensionLevel = this.ascensionLevel;
        GameActionManager.turn = this.turn;

        AbstractDungeon.player = playerState.loadPlayer();

        phaseStart = recordLoadPhase("load_player_ns", phaseStart);
        curMapNodeState.loadMapRoomNode(AbstractDungeon.currMapNode);
        phaseStart = recordLoadPhase("load_map_ns", phaseStart);

        AbstractDungeon.isScreenUp = isScreenUp;
        AbstractDungeon.screen = screen;

        AbstractDungeon.previousScreen = previousScreen;


        AbstractDungeon.dungeonMapScreen.close();
        AbstractDungeon.floorNum = floorNum;
        AbstractDungeon.actionManager.mantraGained = mantraGained;

        GameActionManager.totalDiscardedThisTurn = totalDiscardedThisTurn;

        AbstractDungeon.gridSelectScreen.selectedCards.clear();
        AbstractDungeon.gridSelectScreen.confirmButton.hb.clicked = false;

        AbstractDungeon.actionManager.cardQueue.clear();

        if (handSelectScreenState != null) {
            handSelectScreenState.loadHandSelectScreenState();
        } else if (gridCardSelectScreenState != null) {
            gridCardSelectScreenState.loadGridSelectScreen();
        } else if (cardRewardScreenState != null) {
            cardRewardScreenState.loadCardRewardScreen();
        }

        if (!shouldGoFast && !isScreenUp) {
            CombatRewardScreenState.loadCombatRewardScreen();
        }

        AbstractPlayer player = AbstractDungeon.player;
        ArrayList<AbstractCard> allCards = getAllCards(player);


        AbstractDungeon.actionManager.cardsPlayedThisTurn.clear();
        AbstractDungeon.actionManager.cardsPlayedThisCombat.clear();

        CountLessonLearnedHitsPatch.count = lessonLearnedCount;
        CountParasitesPatch.count = parasiteCount;

        for (Integer integer : this.cardsPlayedThisTurn) {
            AbstractDungeon.actionManager.cardsPlayedThisTurn
                    .add(allCards.get(integer));
        }
        for (CardState card : this.cardsPlayedThisTurnBackup) {
            AbstractDungeon.actionManager.cardsPlayedThisTurn
                    .add(card.loadCard());
        }

        for (CardStateContainer cardStateContainer : this.cardsPlayedThisCombat) {
            AbstractDungeon.actionManager.cardsPlayedThisCombat
                    .add(cardStateContainer.loadCard(allCards));
        }
        AbstractDungeon.gridSelectScreen.selectedCards.clear();
        for (CardStateContainer container : this.gridSelectedCards) {
            AbstractDungeon.gridSelectScreen.selectedCards
                    .add(container.loadCard(allCards));
        }
        if (!this.gridSelectedCards.isEmpty()) {
//            System.err
//                    .println("there were selected cards " + this.gridSelectedCards + " " + allCards
//                            .get(this.gridSelectedCards.get(0)));
        }

        DrawCardAction.drawnCards.clear();
        for (CardStateContainer card : this.drawnCards) {
            DrawCardAction.drawnCards.add(card.loadCard(allCards));
        }

        phaseStart = recordLoadPhase("load_ui_history_ns", phaseStart);


        for (AbstractMonster monster : AbstractDungeon.getCurrRoom().monsters.monsters) {
            monster.applyPowers();
        }
        AbstractDungeon.player.hand.applyPowers();

        rngState.loadRng(floorNum);

        AbstractDungeon.player.isEndingTurn = false;
        AbstractDungeon.player.endTurnQueued = false;
        AbstractDungeon.overlayMenu.endTurnButton.enable();

        AbstractDungeon.player.endTurnQueued = endTurnQueued;
        AbstractDungeon.player.isEndingTurn = isEndingTurn;

        ReflectionHacks
                .setPrivate(AbstractDungeon.gridSelectScreen, GridCardSelectScreen.class, "hoveredCard", null);
        ReflectionHacks.setPrivateStatic(TheBombPower.class, "bombIdOffset", bombIdOffset);

        for (String key : StateFactories.elementFactories.keySet()) {
            additionalElements.get(key).restore();
        }

        AbstractDungeon.lastCombatMetricKey = this.lastCombatMetricKey;
        recordLoadPhase("load_postprocess_ns", phaseStart);
        addRuntime("load_total_ns", System.nanoTime() - startLoad);
    }

    private static long recordLoadPhase(String name, long phaseStart) {
        long now = System.nanoTime();
        addRuntime(name, now - phaseStart);
        return now;
    }

    public void loadInitialState() {
        if (shouldGoFast) {
            System.err.println("Skipping Splash Screen for Char Select");

            // Sets the current dungeon
            Settings.seed = 123L;
            AbstractDungeon.generateSeeds();
            AbstractDungeon.screen = null;
            AbstractDungeon.previousScreen = null;

            new Exordium(CardCrawlGame.characterManager
                    .getCharacter(playerState.chosenClass), new ArrayList<>());

            AbstractDungeon.currMapNode.room = new EmptyRoom();

            CardCrawlGame.mode = CardCrawlGame.GameMode.GAMEPLAY;

            AbstractDungeon.gridSelectScreen = new GridCardSelectScreen();

        }

        loadState();
    }

    public int getPlayerHealth() {
        return playerState.getCurrentHealth();
    }

    public int getNumSlimes() {
        return playerState.getNumSlimes();
    }

    public String encode() {
        JsonObject saveStateJson = new JsonObject();

        saveStateJson.addProperty("floor_num", floorNum);

        saveStateJson.addProperty("turn", turn);

        saveStateJson.addProperty("screen_name", screen.name());
        saveStateJson.addProperty("previous_screen_name", previousScreen != null ? previousScreen
                .name() : null);

        saveStateJson.addProperty("player_state", playerState.encode());
        saveStateJson.addProperty("rng_state", rngState.encode());

        saveStateJson.addProperty("cur_map_node_state", curMapNodeState.encode());
        saveStateJson.addProperty("is_screen_up", isScreenUp);
        saveStateJson.addProperty("ascension_level", ascensionLevel);

        saveStateJson.addProperty("mantra_gained", mantraGained);

        saveStateJson.addProperty("bomb_id_offset", bombIdOffset);
        saveStateJson.addProperty("total_discarded_this_turn", totalDiscardedThisTurn);
        saveStateJson.addProperty("lastCombatMetricKey", lastCombatMetricKey);
        saveStateJson.addProperty("lesson_learned_count", lessonLearnedCount);
        saveStateJson.addProperty("parasite_count", parasiteCount);
        saveStateJson.addProperty("end_turn_queued", endTurnQueued);
        saveStateJson.addProperty("is_ending_turn", isEndingTurn);
        saveStateJson.addProperty("grid_card_select_amount", gridCardSelectAmount);
        saveStateJson.add("hand_select_screen_state", handSelectScreenState == null ? null : handSelectScreenState
                .jsonEncode());
        saveStateJson.add("grid_card_select_screen_state", gridCardSelectScreenState == null ? null : gridCardSelectScreenState
                .jsonEncode());
        saveStateJson.add("card_reward_screen_state", cardRewardScreenState == null ? null : cardRewardScreenState
                .jsonEncode());
        saveStateJson.add("cards_played_this_turn", intListToJson(cardsPlayedThisTurn));
        saveStateJson.add("cards_played_this_turn_backup", cardStateListToJson(cardsPlayedThisTurnBackup));
        saveStateJson.add("cards_played_this_combat", cardStateContainerListToJson(cardsPlayedThisCombat));
        saveStateJson.add("grid_selected_cards", cardStateContainerListToJson(gridSelectedCards));
        saveStateJson.add("drawn_cards", cardStateContainerListToJson(drawnCards));

        for (String key : StateFactories.elementFactories.keySet()) {
            saveStateJson.addProperty(key, additionalElements.get(key).encode());
        }

        return saveStateJson.toString();
    }

    public JsonObject jsonEncode() {
        JsonObject saveStateJson = new JsonObject();

        saveStateJson.addProperty("floor_num", floorNum);

        saveStateJson.addProperty("turn", turn);

        saveStateJson.addProperty("screen_name", screen.name());
        saveStateJson.addProperty("previous_screen_name", previousScreen != null ? previousScreen
                .name() : null);
        saveStateJson.addProperty("is_screen_up", isScreenUp);
        saveStateJson.addProperty("ascension_level", ascensionLevel);
        saveStateJson.addProperty("mantra_gained", mantraGained);
        saveStateJson.addProperty("bomb_id_offset", bombIdOffset);
        saveStateJson.addProperty("total_discarded_this_turn", totalDiscardedThisTurn);

        saveStateJson.add("player_state", playerState.jsonEncode());
        saveStateJson.add("rng_state", rngState.jsonEncode());
        saveStateJson.add("cur_map_node_state", curMapNodeState.jsonEncode());
        saveStateJson.addProperty("lastCombatMetricKey", lastCombatMetricKey);
        saveStateJson.addProperty("lesson_learned_count", lessonLearnedCount);
        saveStateJson.addProperty("parasite_count", parasiteCount);
        saveStateJson.addProperty("end_turn_queued", endTurnQueued);
        saveStateJson.addProperty("is_ending_turn", isEndingTurn);
        saveStateJson.addProperty("grid_card_select_amount", gridCardSelectAmount);
        saveStateJson.add("hand_select_screen_state", handSelectScreenState == null ? null : handSelectScreenState
                .jsonEncode());
        saveStateJson.add("grid_card_select_screen_state", gridCardSelectScreenState == null ? null : gridCardSelectScreenState
                .jsonEncode());
        saveStateJson.add("card_reward_screen_state", cardRewardScreenState == null ? null : cardRewardScreenState
                .jsonEncode());
        saveStateJson.add("cards_played_this_turn", intListToJson(cardsPlayedThisTurn));
        saveStateJson.add("cards_played_this_turn_backup", cardStateListToJson(cardsPlayedThisTurnBackup));
        saveStateJson.add("cards_played_this_combat", cardStateContainerListToJson(cardsPlayedThisCombat));
        saveStateJson.add("grid_selected_cards", cardStateContainerListToJson(gridSelectedCards));
        saveStateJson.add("drawn_cards", cardStateContainerListToJson(drawnCards));

        for (String key : StateFactories.elementFactories.keySet()) {
            saveStateJson.add(key, additionalElements.get(key).jsonEncode());
        }

        return saveStateJson;
    }

    public String diffEncode() {
        JsonObject saveStateJson = new JsonObject();

        saveStateJson.addProperty("screen_name", screen.name());
        saveStateJson.addProperty("previous_screen_name", previousScreen != null ? previousScreen
                .name() : null);
        saveStateJson.addProperty("is_screen_up", isScreenUp);
        saveStateJson.addProperty("turn", turn);
        saveStateJson.addProperty("mantra_gained", mantraGained);
        saveStateJson.addProperty("end_turn_queued", endTurnQueued);
        saveStateJson.addProperty("is_ending_turn", isEndingTurn);
        saveStateJson.addProperty("lesson_learned_count", lessonLearnedCount);
        saveStateJson.addProperty("parasite_count", parasiteCount);
        saveStateJson.addProperty("grid_card_select_amount", gridCardSelectAmount);
        saveStateJson.addProperty("rng_state", rngState.encode());
        saveStateJson.addProperty("cur_map_node_state", curMapNodeState.diffEncode());
        saveStateJson.addProperty("player_state", playerState.diffEncode());
        saveStateJson.addProperty("total_discarded_this_turn", totalDiscardedThisTurn);
        saveStateJson.add("cards_played_this_turn", intListToJson(cardsPlayedThisTurn));
        saveStateJson.add("cards_played_this_turn_backup", cardStateListToJson(cardsPlayedThisTurnBackup));
        saveStateJson.add("cards_played_this_combat", cardStateContainerListToJson(cardsPlayedThisCombat));
        saveStateJson.add("grid_selected_cards", cardStateContainerListToJson(gridSelectedCards));
        saveStateJson.add("drawn_cards", cardStateContainerListToJson(drawnCards));
        saveStateJson.add("hand_select_screen_state", handSelectScreenState == null ? null : handSelectScreenState
                .diffEncode());
        saveStateJson.add("grid_card_select_screen_state", gridCardSelectScreenState == null ? null : gridCardSelectScreenState
                .diffEncode());
        saveStateJson.add("card_reward_screen_state", cardRewardScreenState == null ? null : cardRewardScreenState
                .diffEncode());

        return saveStateJson.toString();
    }

    public static boolean diff(String diffString1, String diffString2) {
        JsonObject one = new JsonParser().parse(diffString1).getAsJsonObject();
        JsonObject two = new JsonParser().parse(diffString2).getAsJsonObject();
        JsonObject normalizedOne = StateJsonHelper.normalizeCardUuids(one).getAsJsonObject();
        JsonObject normalizedTwo = StateJsonHelper.normalizeCardUuids(two).getAsJsonObject();
        StateJsonHelper.normalizePlayedCardHistoryForDiff(normalizedOne);
        StateJsonHelper.normalizePlayedCardHistoryForDiff(normalizedTwo);

        boolean allMatch = true;

        boolean playerMatch = PlayerState
                .diff(one.get("player_state").getAsString(), two.get("player_state").getAsString());
        if (!playerMatch) {
            allMatch = false;
            System.err.println("player state mismatch");
        }

        boolean roomMatch = MapRoomNodeState
                .diff(one.get("cur_map_node_state").getAsString(), two.get("cur_map_node_state")
                                                                      .getAsString());
        if (!roomMatch) {
            allMatch = false;
            System.err.println("room state mismatch");
        }

        boolean rngMatch = one.get("rng_state").getAsString()
                              .equals(two.get("rng_state").getAsString());
        if (!rngMatch) {
            allMatch = false;
            System.err.println(one.get("rng_state").getAsString());
            System.err.println("----------------------------------------------");
            System.err.println(two.get("rng_state").getAsString());
        }

        boolean discardCountMatch = one.get("total_discarded_this_turn").getAsInt() ==
                two.get("total_discarded_this_turn").getAsInt();
        if (!discardCountMatch) {
            allMatch = false;
            System.err.println("total_discarded_this_turn state mismatch");
            System.err.println(one.get("total_discarded_this_turn").getAsInt());
            System.err.println("----------------------------------------------");
            System.err.println(two.get("total_discarded_this_turn").getAsInt());
        }

        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "screen_name") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "previous_screen_name") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "is_screen_up") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "turn") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "mantra_gained") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "end_turn_queued") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "is_ending_turn") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "lesson_learned_count") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "parasite_count") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "grid_card_select_amount") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "cards_played_this_turn") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "cards_played_this_turn_backup") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "cards_played_this_combat") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "grid_selected_cards") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "drawn_cards") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "hand_select_screen_state") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "grid_card_select_screen_state") && allMatch;
        allMatch = compareJsonField(normalizedOne, normalizedTwo, one, two, "card_reward_screen_state") && allMatch;

        return allMatch;
    }

    private static boolean compareJsonField(JsonObject normalizedOne, JsonObject normalizedTwo,
                                            JsonObject originalOne, JsonObject originalTwo, String key) {
        JsonElement oneElement = normalizedOne.get(key);
        JsonElement twoElement = normalizedTwo.get(key);

        if (oneElement == null) {
            oneElement = com.google.gson.JsonNull.INSTANCE;
        }
        if (twoElement == null) {
            twoElement = com.google.gson.JsonNull.INSTANCE;
        }

        boolean matches = oneElement.equals(twoElement);
        if (!matches) {
            System.err.println(key + " state mismatch");
            System.err.println(valueOrNull(originalOne, key).toString());
            System.err.println("----------------------------------------------");
            System.err.println(valueOrNull(originalTwo, key).toString());
        }

        return matches;
    }

    private static JsonElement valueOrNull(JsonObject json, String key) {
        JsonElement value = json.get(key);
        return value == null ? com.google.gson.JsonNull.INSTANCE : value;
    }

    private static ArrayList<AbstractCard> getAllCards(AbstractPlayer player) {
        ArrayList<AbstractCard> allCards = new ArrayList<>();
        allCards.addAll(player.masterDeck.group);
        allCards.addAll(player.drawPile.group);
        allCards.addAll(player.hand.group);
        allCards.addAll(player.discardPile.group);
        allCards.addAll(player.exhaustPile.group);
        allCards.addAll(player.limbo.group);

        // Selection screens can leave the played card reachable only through cardInUse.
        addCardByIdentityIfMissing(allCards, player.cardInUse);

        // Keep extra index slots reconstructible: the hand screen snapshot restores
        // both selected cards and its current action before loadState rebuilds this list.
        if (AbstractDungeon.isScreenUp && AbstractDungeon.screen == AbstractDungeon.CurrentScreen.HAND_SELECT) {
            addCardsByIdentityIfMissing(allCards, AbstractDungeon.handCardSelectScreen.selectedCards.group);

            AbstractGameAction currentAction = AbstractDungeon.actionManager.currentAction;
            if (currentAction instanceof DualWieldAction) {
                ArrayList<AbstractCard> cannotDuplicate = ReflectionHacks
                        .getPrivate(currentAction, DualWieldAction.class, "cannotDuplicate");
                addCardsByIdentityIfMissing(allCards, cannotDuplicate);
            } else if (currentAction instanceof ArmamentsAction) {
                ArrayList<AbstractCard> cannotUpgrade = ReflectionHacks
                        .getPrivate(currentAction, ArmamentsAction.class, "cannotUpgrade");
                addCardsByIdentityIfMissing(allCards, cannotUpgrade);
            }
        }

        return allCards;
    }

    static <T> void addCardByIdentityIfMissing(ArrayList<T> allCards, T candidate) {
        if (candidate == null) {
            return;
        }

        for (T existing : allCards) {
            if (existing == candidate) {
                return;
            }
        }

        allCards.add(candidate);
    }

    static <T> void addCardsByIdentityIfMissing(ArrayList<T> allCards, Iterable<? extends T> candidates) {
        if (candidates == null) {
            return;
        }

        for (T candidate : candidates) {
            addCardByIdentityIfMissing(allCards, candidate);
        }
    }

    static <T> IdentityHashMap<T, Integer> identityIndexMap(List<T> values) {
        IdentityHashMap<T, Integer> indices = new IdentityHashMap<>();
        for (int index = 0; index < values.size(); index++) {
            T value = values.get(index);
            if (!indices.containsKey(value)) {
                indices.put(value, index);
            }
        }
        return indices;
    }

    private static boolean hasValue(JsonObject json, String key) {
        return json.has(key) && !json.get(key).isJsonNull();
    }

    private static JsonObject getOptionalObject(JsonObject json, String key) {
        if (!hasValue(json, key)) {
            return null;
        }

        JsonElement element = json.get(key);
        if (element.isJsonObject()) {
            return element.getAsJsonObject();
        }

        return new JsonParser().parse(element.getAsString()).getAsJsonObject();
    }

    private static int getOptionalInt(JsonObject json, String key, int defaultValue) {
        return hasValue(json, key) ? json.get(key).getAsInt() : defaultValue;
    }

    private static boolean getOptionalBoolean(JsonObject json, String key, boolean defaultValue) {
        return hasValue(json, key) ? json.get(key).getAsBoolean() : defaultValue;
    }

    private static String getOptionalString(JsonObject json, String key, String defaultValue) {
        return hasValue(json, key) ? json.get(key).getAsString() : defaultValue;
    }

    private static JsonArray intListToJson(ArrayList<Integer> values) {
        JsonArray json = new JsonArray();
        for (Integer value : values) {
            json.add(value);
        }
        return json;
    }

    private static ArrayList<Integer> intListFromJson(JsonObject json, String key) {
        ArrayList<Integer> values = new ArrayList<>();
        if (!hasValue(json, key)) {
            return values;
        }

        for (JsonElement element : json.get(key).getAsJsonArray()) {
            values.add(element.getAsInt());
        }
        return values;
    }

    private static JsonArray cardStateListToJson(ArrayList<CardState> cards) {
        JsonArray json = new JsonArray();
        for (CardState card : cards) {
            json.add(card.jsonEncode());
        }
        return json;
    }

    private static ArrayList<CardState> cardStateListFromJson(JsonObject json, String key) {
        ArrayList<CardState> cards = new ArrayList<>();
        if (!hasValue(json, key)) {
            return cards;
        }

        for (JsonElement element : json.get(key).getAsJsonArray()) {
            cards.add(CardState.forJson(element.getAsJsonObject()));
        }
        return cards;
    }

    private static JsonArray cardStateContainerListToJson(ArrayList<CardStateContainer> cards) {
        JsonArray json = new JsonArray();
        for (CardStateContainer card : cards) {
            json.add(card.jsonEncode());
        }
        return json;
    }

    private static ArrayList<CardStateContainer> cardStateContainerListFromJson(JsonObject json, String key) {
        ArrayList<CardStateContainer> cards = new ArrayList<>();
        if (!hasValue(json, key)) {
            return cards;
        }

        for (JsonElement element : json.get(key).getAsJsonArray()) {
            cards.add(CardStateContainer.fromJson(element.getAsJsonObject()));
        }
        return cards;
    }

    public static class CardStateContainer {
        private int cardIndex = -1;
        private CardState cardState = null;

        public static CardStateContainer forCard(AbstractCard card, ArrayList<AbstractCard> allCards) {
            return forCard(card, identityIndexMap(allCards));
        }

        private static CardStateContainer forCard(AbstractCard card,
                                                  IdentityHashMap<AbstractCard, Integer> cardIndices) {
            CardStateContainer result = new CardStateContainer();
            Integer index = cardIndices.get(card);
            if (index == null) {
                // Powers don't have indeces
                result.cardState = CardState.forCard(card);
            } else {
                result.cardIndex = index;
            }

            return result;
        }

        public static CardStateContainer fromJson(JsonObject json) {
            CardStateContainer result = new CardStateContainer();
            result.cardIndex = json.get("card_index").getAsInt();

            JsonElement cardStateElement = json.get("card_state");
            result.cardState = cardStateElement == null || cardStateElement
                    .isJsonNull() ? null : CardState.forJson(cardStateElement.getAsJsonObject());

            return result;
        }

        public AbstractCard loadCard(ArrayList<AbstractCard> allCards) {
            if (cardIndex == -1) {
                return cardState.loadCard();
            } else {
                return allCards.get(cardIndex);
            }
        }

        public JsonObject jsonEncode() {
            JsonObject json = new JsonObject();
            json.addProperty("card_index", cardIndex);
            json.add("card_state", cardState == null ? null : cardState.jsonEncode());
            return json;
        }
    }

    public static SaveState forFile(String fileName) throws IOException {
        try (FileInputStream fis = new FileInputStream(fileName);
             InputStreamReader isr = new InputStreamReader(fis, StandardCharsets.UTF_8);
             BufferedReader reader = new BufferedReader(isr)) {
            return new SaveState(new JsonParser()
                    .parse(reader.lines().collect(Collectors.joining()))
                    .getAsJsonObject());

        }
    }

    @SpirePatch(clz = LessonLearnedAction.class, method = "update")
    public static class CountLessonLearnedHitsPatch {
        public static int count = 0;

        @SpireInsertPatch(loc = 47)
        public static void incrementNumber(LessonLearnedAction action) {
            count++;
        }
    }

    @SpirePatch(clz = AddCardToDeckAction.class, method = "update")
    public static class CountParasitesPatch {
        public static int count = 0;

        @SpirePrefixPatch
        public static void incrementNumber(AddCardToDeckAction action) {
            count++;
        }
    }
}
