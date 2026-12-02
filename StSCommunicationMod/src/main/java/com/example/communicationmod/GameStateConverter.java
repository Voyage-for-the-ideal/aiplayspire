package com.example.communicationmod;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.megacrit.cardcrawl.cards.AbstractCard;
import com.megacrit.cardcrawl.core.AbstractCreature;
import com.megacrit.cardcrawl.core.CardCrawlGame;
import com.megacrit.cardcrawl.core.Settings;
import com.megacrit.cardcrawl.dungeons.AbstractDungeon;
import com.megacrit.cardcrawl.helpers.CardLibrary;
import com.megacrit.cardcrawl.helpers.EventHelper;
import com.megacrit.cardcrawl.helpers.ModHelper;
import com.megacrit.cardcrawl.monsters.AbstractMonster;
import com.megacrit.cardcrawl.monsters.EnemyMoveInfo;
import com.megacrit.cardcrawl.map.MapRoomNode;
import com.megacrit.cardcrawl.orbs.AbstractOrb;
import com.megacrit.cardcrawl.potions.AbstractPotion;
import com.megacrit.cardcrawl.potions.PotionSlot;
import com.megacrit.cardcrawl.powers.AbstractPower;
import com.megacrit.cardcrawl.relics.AbstractRelic;
import com.megacrit.cardcrawl.rewards.RewardItem;
import com.megacrit.cardcrawl.rewards.chests.AbstractChest;
import com.megacrit.cardcrawl.rooms.AbstractRoom;
import com.megacrit.cardcrawl.rooms.MonsterRoomBoss;
import com.megacrit.cardcrawl.rooms.TreasureRoom;
import com.megacrit.cardcrawl.rooms.TreasureRoomBoss;
import com.megacrit.cardcrawl.screens.mainMenu.MainMenuScreen;
import com.megacrit.cardcrawl.screens.select.GridCardSelectScreen;
import com.megacrit.cardcrawl.ui.buttons.GridSelectConfirmButton;
import com.megacrit.cardcrawl.ui.buttons.EndTurnButton;
import com.megacrit.cardcrawl.ui.panels.EnergyPanel;
import basemod.ReflectionHacks;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

public class GameStateConverter {
    private static final Gson gson = new GsonBuilder().setPrettyPrinting().create();

    public static Map<String, Object> getCardInfo(String cardId) {
        AbstractCard card = CardLibrary.getCard(cardId);
        if (card == null) {
            Map<String, Object> error = new HashMap<>();
            error.put("error", "Card not found: " + cardId);
            return error;
        }
        return convertCardToJson(card, -1);
    }

    public static String getGameStateJson() {
        // isInARun() flips to false the moment the player dies (!isDead clause),
        // even though the death settlement chain (DeathScreen + the unlock
        // screens on the way back to the menu) still runs in GAMEPLAY mode with
        // the dungeon mounted. Report that chain as a controllable GAME_OVER
        // screen; only the real menu (mode CHAR_SELECT) is MAIN_MENU/CHAR_SELECT.
        // Remaining in-run transient moments (loading, act transitions) and
        // out-of-run transients keep the legacy error JSON for client retries.
        if (!CardCrawlGame.isInARun()) {
            if (ChoiceScreenUtils.isSettlementScreenActive()) {
                return buildGameOverStateJson();
            }
            return buildOutOfRunStateJson();
        }
        if (AbstractDungeon.player == null || AbstractDungeon.currMapNode == null || AbstractDungeon.getCurrRoom() == null) {
            return "{\"error\": \"Game not running or player not initialized\"}";
        }

        Map<String, Object> state = new HashMap<>();
        state.put("seed_group", java.util.UUID.nameUUIDFromBytes(
                ("seed:" + Settings.seed).getBytes(java.nio.charset.StandardCharsets.UTF_8)).toString());
        Map<String, Object> runMode = new LinkedHashMap<>();
        runMode.put("is_daily", Settings.isDailyRun); runMode.put("is_endless", Settings.isEndless);
        runMode.put("is_trial", Settings.isTrial); runMode.put("is_beta", Settings.isBeta);
        runMode.put("chose_seed", Settings.seedSet); runMode.put("special_seed", Settings.specialSeed);
        state.put("run_mode", runMode);

        // Player Info
        Map<String, Object> playerInfo = new HashMap<>();
        playerInfo.put("current_hp", AbstractDungeon.player.currentHealth);
        playerInfo.put("max_hp", AbstractDungeon.player.maxHealth);
        playerInfo.put("block", AbstractDungeon.player.currentBlock);
        playerInfo.put("energy", EnergyPanel.totalCount); // Correct way to get energy
        playerInfo.put("gold", AbstractDungeon.player.gold);
        
        // Extended Player Info
        if (!AbstractDungeon.player.powers.isEmpty()) {
            playerInfo.put("powers", convertCreaturePowersToJson(AbstractDungeon.player));
        }
        if (AbstractDungeon.player.orbs != null && !AbstractDungeon.player.orbs.isEmpty() && AbstractDungeon.player.maxOrbs > 0) {
            playerInfo.put("orbs", convertOrbsToJson(AbstractDungeon.player.orbs));
        }
        state.put("player", playerInfo);
        
        // Relics & Potions
        state.put("relics", convertRelicsToJson(AbstractDungeon.player.relics));
        state.put("potions", convertPotionsToJson(AbstractDungeon.player.potions));

        // Master Deck
        state.put("deck", convertCardGroup(AbstractDungeon.player.masterDeck.group));

        // Cards
        state.put("hand", convertCardGroup(AbstractDungeon.player.hand.group));
        state.put("draw_pile", convertCardGroup(AbstractDungeon.player.drawPile.group));
        state.put("discard_pile", convertCardGroup(AbstractDungeon.player.discardPile.group));
        state.put("exhaust_pile", convertCardGroup(AbstractDungeon.player.exhaustPile.group));
        
        // Legacy size fields for compatibility
        state.put("draw_pile_size", AbstractDungeon.player.drawPile.size());
        state.put("discard_pile_size", AbstractDungeon.player.discardPile.size());
        state.put("exhaust_pile_size", AbstractDungeon.player.exhaustPile.size());

        // Monsters
        List<Map<String, Object>> monsters = new ArrayList<>();
        if (AbstractDungeon.getCurrRoom().phase == AbstractRoom.RoomPhase.COMBAT) {
            for (AbstractMonster m : AbstractDungeon.getMonsters().monsters) {
                if (!m.isDeadOrEscaped()) {
                    monsters.add(convertMonsterToJson(m));
                }
            }
        }
        state.put("monsters", monsters);

        // Room Info
        state.put("floor", AbstractDungeon.floorNum);
        state.put("act", AbstractDungeon.actNum);
        state.put("next_boss", AbstractDungeon.bossKey == null ? "UNKNOWN" : AbstractDungeon.bossKey);
        state.put("room_phase", AbstractDungeon.getCurrRoom().phase.name());
        state.put("character", AbstractDungeon.player.chosenClass.name());
        state.put("ascension_level", AbstractDungeon.ascensionLevel);

        // Screen Info
        ChoiceScreenUtils.ChoiceType currentChoiceType = ChoiceScreenUtils.getCurrentChoiceType();
        state.put("visible_boss", getVisibleBoss());
        state.put("screen_type", currentChoiceType.name());
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.GAME_OVER) {
            state.put("game_over_reason", getGameOverReason());
        }
        state.put("choice_list", ChoiceScreenUtils.getCurrentChoiceList());
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.SHOP_SCREEN) {
            state.put("shop_inventory", ShopInventory.items());
            state.put("shop_purge_cost", com.megacrit.cardcrawl.shop.ShopScreen.actualPurgeCost);
            state.put("shop_purge_available", AbstractDungeon.shopScreen.purgeAvailable);
        }
        state.put("can_proceed", ChoiceScreenUtils.isConfirmButtonAvailable());
        state.put("can_cancel", ChoiceScreenUtils.isCancelButtonAvailable());
        Map<String, Object> keys = new LinkedHashMap<>();
        keys.put("ruby", Settings.hasRubyKey);
        keys.put("emerald", Settings.hasEmeraldKey);
        keys.put("sapphire", Settings.hasSapphireKey);
        state.put("keys", keys);

        // Chest contents are pre-rolled at room entry (AbstractChest
        // randomizeReward), so clients can weigh opening against leaving
        // before the Cursed Key curse resolves on open.
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.CHEST) {
            Map<String, Object> chestInfo = describeChest(AbstractDungeon.getCurrRoom());
            if (chestInfo != null) {
                state.putAll(chestInfo);
            }
        }

        // Card-reward choices need structured, language-independent card data.
        // `choice_list` remains a human-readable display field; clients that make
        // model decisions should use this field's stable ID and upgrade count.
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.CARD_REWARD) {
            state.put("post_boss_card_reward", AbstractDungeon.getCurrRoom() instanceof MonsterRoomBoss
                    && AbstractDungeon.getCurrRoom().phase == AbstractRoom.RoomPhase.COMPLETE);
            state.put("card_reward_cards",
                convertChoiceCardsToJson(AbstractDungeon.cardRewardScreen.rewardGroup, 0));
        }

        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.EVENT) {
            state.put("event", EventStateExtractor.extract(
                AbstractDungeon.getCurrRoom().event,
                ChoiceScreenUtils.getEventScreenButtons()));
        }

        // GRID metadata: expose purpose, numCards, and selected count for AI-driven card selection
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.GRID) {
            GridCardSelectScreen grid = AbstractDungeon.gridSelectScreen;

            int numCards = (int) ReflectionHacks.getPrivate(
                grid, GridCardSelectScreen.class, "numCards");
            state.put("grid_num_cards", numCards);

            java.util.ArrayList<AbstractCard> selectedCards =
                (java.util.ArrayList<AbstractCard>) ReflectionHacks.getPrivate(
                    grid, GridCardSelectScreen.class, "selectedCards");
            state.put("grid_selected_count", selectedCards.size());
            state.put("grid_confirm_up", grid.confirmScreenUp);
            state.put("grid_selected_cards", convertCardGroup(selectedCards));

            boolean forPurge = (boolean) ReflectionHacks.getPrivate(
                grid, GridCardSelectScreen.class, "forPurge");
            boolean forUpgrade = (boolean) ReflectionHacks.getPrivate(
                grid, GridCardSelectScreen.class, "forUpgrade");
            boolean forTransform = (boolean) ReflectionHacks.getPrivate(
                grid, GridCardSelectScreen.class, "forTransform");

            String purpose;
            if (forPurge) {
                purpose = "purge";
            } else if (forUpgrade) {
                purpose = "upgrade";
            } else if (ChoiceScreenUtils.gridIsTransform(forTransform, ChoiceScreenUtils.astrolabeSelectionPending())) {
                purpose = "transform";
            } else if (AbstractDungeon.getCurrRoom().event != null
                    && "TheLibrary".equals(AbstractDungeon.getCurrRoom().event.getClass().getSimpleName())) {
                purpose = "generated_card_reward";
            } else {
                String confirmText = (String) ReflectionHacks.getPrivate(
                    grid.confirmButton, GridSelectConfirmButton.class, "buttonText");
                if (confirmText != null) {
                    confirmText = confirmText.toLowerCase();
                    if (confirmText.contains("duplicate")) {
                        purpose = "duplicate";
                    } else if (confirmText.contains("transform")) {
                        purpose = "transform";
                    } else if (confirmText.contains("upgrade")) {
                        purpose = "upgrade";
                    } else if (confirmText.contains("remove")) {
                        purpose = "purge";
                    } else {
                        purpose = "unknown";
                    }
                } else {
                    purpose = "unknown";
                }
            }
            state.put("grid_purpose", purpose);
            int choiceOffset = ChoiceScreenUtils.isConfirmButtonAvailable() ? 1 : 0;
            state.put("grid_cards", convertChoiceCardsToJson(grid.targetGroup.group, choiceOffset));
        }

        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.COMBAT_REWARD) {
            state.put("reward_choices", convertCombatRewardsToJson());
        }

        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.CARD_REWARD && AbstractDungeon.cardRewardScreen != null) {
            List<String> rewardIds = new ArrayList<>();
            for (com.megacrit.cardcrawl.cards.AbstractCard c : AbstractDungeon.cardRewardScreen.rewardGroup) {
                rewardIds.add(c.cardID);
            }
            state.put("reward_card_ids", rewardIds);
        }

        // Map Facts (AI-agnostic): full map graph + current node + current legal map targets
        state.put("first_room_chosen", AbstractDungeon.firstRoomChosen);
        state.put("map_ascii", renderMapAscii());
        state.put("map_position", convertMapPositionToJson());
        state.put("map_choices_human", ChoiceScreenUtils.getCurrentChoiceType() == ChoiceScreenUtils.ChoiceType.MAP ? ChoiceScreenUtils.getCurrentChoiceList() : new ArrayList<>());
        state.put("event_chances", resolveEventChancesForCurrentRun());
        state.put("path_history", buildPathHistory());
        state.put("map_nodes", convertMapNodesToJson());
        state.put("current_map_node", convertCurrentMapNodeToJson());
        if (currentChoiceType == ChoiceScreenUtils.ChoiceType.MAP) {
            state.put("current_map_choices", convertCurrentMapChoicesToJson());
        } else {
            state.put("current_map_choices", new ArrayList<>());
        }

        // Turn Info
        boolean isEndTurnButtonEnabled = false;
        if (AbstractDungeon.overlayMenu != null && AbstractDungeon.overlayMenu.endTurnButton != null) {
            isEndTurnButtonEnabled = (boolean) ReflectionHacks.getPrivate(AbstractDungeon.overlayMenu.endTurnButton, EndTurnButton.class, "enabled");
        }
        state.put("is_end_turn_button_enabled", isEndTurnButtonEnabled);

        String json = gson.toJson(state);
        // System.out.println("Generated Game State: " + json); // Too verbose, maybe just summary
        System.out.println("State Summary: Floor=" + AbstractDungeon.floorNum + ", HP=" + AbstractDungeon.player.currentHealth +
                           ", Screen=" + state.get("screen_type") + ", EndTurnEnabled=" + isEndTurnButtonEnabled);
        return json;
    }

    /**
     * Compact GAME_OVER state for the death settlement chain. Only the fields
     * the framework needs to click through death/unlock screens and log run_end
     * are reported; room_phase is deliberately omitted so the client never
     * mistakes the settlement chain for combat.
     */
    private static String buildGameOverStateJson() {
        Map<String, Object> player = new HashMap<>();
        player.put("current_hp", AbstractDungeon.player.currentHealth);
        player.put("max_hp", AbstractDungeon.player.maxHealth);
        player.put("block", AbstractDungeon.player.currentBlock);
        player.put("energy", EnergyPanel.totalCount);
        player.put("gold", AbstractDungeon.player.gold);
        return gson.toJson(settlementStateFields(
                ChoiceScreenUtils.settlementReasonFor(AbstractDungeon.screen),
                ChoiceScreenUtils.settlementChoicesFor(AbstractDungeon.screen),
                AbstractDungeon.floorNum,
                AbstractDungeon.actNum,
                AbstractDungeon.player.chosenClass.name(),
                AbstractDungeon.ascensionLevel,
                player));
    }

    /**
     * Pure field assembly for the settlement GAME_OVER state; package-visible
     * so the no-game-runtime tests can lock the python-facing contract. The
     * player map must carry exactly the five keys the python PlayerState model
     * declares non-optional (current_hp/max_hp/block/energy/gold); a partial
     * map would fail pydantic validation and look like a lost connection.
     */
    static Map<String, Object> settlementStateFields(String reason, ArrayList<String> choices,
                                                     int floor, int act, String character,
                                                     int ascensionLevel,
                                                     Map<String, Object> player) {
        Map<String, Object> state = new HashMap<>();
        state.put("screen_type", "GAME_OVER");
        state.put("game_over_reason", reason);
        state.put("choice_list", choices);
        state.put("can_proceed", false);
        state.put("can_cancel", false);
        state.put("floor", floor);
        state.put("act", act);
        state.put("character", character);
        state.put("ascension_level", ascensionLevel);
        state.put("player", player);
        return state;
    }

    /**
     * Out-of-run state for the auto-next-run flow. Only the controllable menu
     * surfaces are reported; any other menu screen (settings, door cutscene,
     * splash, act transitions, ...) keeps the legacy error JSON so clients
     * treat it as transient and retry.
     */
    private static String buildOutOfRunStateJson() {
        if (!RunSetupUtils.isMenuAvailable()) {
            return "{\"error\": \"Game not running or player not initialized\"}";
        }
        Map<String, Object> state = new HashMap<>();
        if (CardCrawlGame.mainMenuScreen.screen == MainMenuScreen.CurScreen.CHAR_SELECT) {
            state.put("screen_type", "CHAR_SELECT");
            state.put("choice_list", RunSetupUtils.getCharSelectChoices());
            state.put("selected_character", RunSetupUtils.getSelectedCharacterName());
            state.put("ascension_level", RunSetupUtils.charSelect().ascensionLevel);
            state.put("ascension_mode", RunSetupUtils.charSelect().isAscensionMode);
            Integer maxAscension = RunSetupUtils.getSelectedMaxAscension();
            if (maxAscension != null) {
                state.put("ascension_max", maxAscension);
            }
            state.put("can_proceed", RunSetupUtils.isCharSelected() && !CardCrawlGame.mainMenuScreen.isFadingOut);
        } else {
            state.put("screen_type", "MAIN_MENU");
            ArrayList<String> choices = new ArrayList<>();
            if (CardCrawlGame.mainMenuScreen.screen == MainMenuScreen.CurScreen.MAIN_MENU) {
                choices.add("play");
            }
            state.put("choice_list", choices);
            state.put("can_proceed", false);
        }
        state.put("can_cancel", false);
        return gson.toJson(state);
    }

    private static String getGameOverReason() {
        return ChoiceScreenUtils.settlementReasonFor(AbstractDungeon.screen);
    }

    /**
     * Decision-time gating for the boss visible to the player.  Never expose
     * AbstractDungeon.bossList: on A20 it contains a still-hidden second Act III
     * boss.  The room-typed flags are computed in getVisibleBoss() from the live
     * room; this pure function holds the gating rules so they are testable
     * without booting the game.
     */
    static String visibleBossFor(boolean inRun, int floor, int act,
                                 boolean bossRelicRoom, boolean completedBossRoom,
                                 String bossKey) {
        if (!inRun || floor == 0) {
            return "NO_BOSS";
        }
        // Boss relic selection happens while the next Act's boss is not public.
        if (bossRelicRoom) {
            return "NO_BOSS";
        }
        // A completed boss encounter can still show its rare-card reward.  The
        // next Act's boss has not been generated or revealed at that point.
        if (completedBossRoom) {
            return "NO_BOSS";
        }
        if (act == 4) {
            return "Corrupt Heart";
        }
        return bossKey == null ? "NO_BOSS" : bossKey;
    }

    static String getVisibleBoss() {
        AbstractRoom room = AbstractDungeon.getCurrRoom();
        boolean bossRelicRoom = room instanceof TreasureRoomBoss;
        boolean completedBossRoom = room instanceof MonsterRoomBoss
            && room.phase == AbstractRoom.RoomPhase.COMPLETE;
        return visibleBossFor(
            CardCrawlGame.isInARun(),
            AbstractDungeon.floorNum,
            AbstractDungeon.actNum,
            bossRelicRoom,
            completedBossRoom,
            AbstractDungeon.bossKey
        );
    }

    /**
     * Live-object extraction for the chest info block; the pure mapping lives
     * in {@link #buildChestInfo} so it can be unit tested without a running
     * game.
     */
    static Map<String, Object> describeChest(AbstractRoom room) {
        boolean bossChest = room instanceof TreasureRoomBoss;
        AbstractChest chest = bossChest
            ? ((TreasureRoomBoss) room).chest
            : (room instanceof TreasureRoom ? ((TreasureRoom) room).chest : null);
        if (chest == null) {
            return null;
        }
        return buildChestInfo(bossChest, chest.goldReward, chest.GOLD_AMT, chest.relicReward);
    }

    /**
     * Flat chest fields for the /state payload. Gold and relic tier are
     * whatever randomizeReward rolled at room entry; a boss chest reports
     * boss=true with empty content fields (its relics come from the
     * BOSS_REWARD screen, and opening it never triggers Cursed Key).
     */
    static Map<String, Object> buildChestInfo(boolean bossChest, boolean goldReward,
                                              int goldAmount, AbstractChest.RelicReward relicReward) {
        Map<String, Object> chest = new LinkedHashMap<>();
        chest.put("chest_boss", bossChest);
        chest.put("chest_gold_reward", goldReward);
        chest.put("chest_gold_amount", goldReward ? goldAmount : 0);
        chest.put("chest_relic_tier", relicTierName(relicReward));
        return chest;
    }

    static String relicTierName(AbstractChest.RelicReward relicReward) {
        if (relicReward == null) {
            return null;
        }
        switch (relicReward) {
            case COMMON_RELIC: return "common";
            case UNCOMMON_RELIC: return "uncommon";
            case RARE_RELIC: return "rare";
            default: return null;
        }
    }

    private static List<Map<String, Object>> convertChoiceCardsToJson(
            List<AbstractCard> group, int choiceOffset) {
        List<Map<String, Object>> cards = new ArrayList<>();
        for (int i = 0; i < group.size(); i++) {
            Map<String, Object> card = new LinkedHashMap<>(convertCardToJson(group.get(i), i));
            card.put("choice_index", i + choiceOffset);
            cards.add(card);
        }
        return cards;
    }

    private static List<Map<String, Object>> convertCombatRewardsToJson() {
        List<Map<String, Object>> choices = new ArrayList<>();
        ArrayList<RewardItem> rewards = AbstractDungeon.combatRewardScreen.rewards;
        for (int i = 0; i < rewards.size(); i++) {
            RewardItem reward = rewards.get(i);
            Map<String, Object> metadata = combatRewardMetadataFor(reward, i, rewards);
            if (reward.type == RewardItem.RewardType.GOLD || reward.type == RewardItem.RewardType.STOLEN_GOLD)
                metadata.put("amount", reward.goldAmt + reward.bonusGold);
            if (reward.type == RewardItem.RewardType.POTION && reward.potion != null)
                metadata.put("potion_id", reward.potion.ID);
            choices.add(metadata);
        }
        return choices;
    }

    /**
     * Stable reward metadata for clients which must distinguish keys from their
     * linked normal reward.  Kept package-visible to allow a no-game-runtime test.
     */
    static Map<String, Object> combatRewardMetadataFor(
            RewardItem reward, int choiceIndex, List<RewardItem> rewards) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("choice_index", choiceIndex);
        result.put("type", reward.type.name());
        if (reward.relic != null) {
            result.put("relic_id", reward.relic.relicId);
        }
        if (reward.type == RewardItem.RewardType.EMERALD_KEY) {
            result.put("key_type", "emerald");
        } else if (reward.type == RewardItem.RewardType.SAPPHIRE_KEY) {
            result.put("key_type", "sapphire");
        }
        if (reward.relicLink != null) {
            for (int i = 0; i < rewards.size(); i++) {
                if (rewards.get(i) == reward.relicLink) {
                    result.put("linked_reward_index", i);
                    break;
                }
            }
        }
        return result;
    }

    static Map<String, Double> resolveEventChancesForCurrentRun() {
        if (AbstractDungeon.player == null || AbstractDungeon.getCurrRoom() == null) {
            return Collections.emptyMap();
        }

        boolean tinyChestForcesTreasure = false;
        if (AbstractDungeon.player.hasRelic("Tiny Chest")) {
            AbstractRelic tinyChest = AbstractDungeon.player.getRelic("Tiny Chest");
            // EventHelper.roll increments the counter before checking for 4.
            tinyChestForcesTreasure = tinyChest != null && tinyChest.counter == 3;
        }

        return resolveEventChances(
                EventHelper.getChances(),
                AbstractDungeon.floorNum,
                AbstractDungeon.getCurrRoom() instanceof com.megacrit.cardcrawl.rooms.ShopRoom,
                ModHelper.isModEnabled("DeadlyEvents"),
                tinyChestForcesTreasure,
                AbstractDungeon.player.hasRelic("Juzu Bracelet"),
                Settings.isEndless,
                AbstractDungeon.player.hasBlight("MimicInfestation")
        );
    }

    static Map<String, Double> resolveEventChances(List<Float> preRollChances, int floorNumber,
                                                  boolean isCurrentRoomShop, boolean hasDeadlyEvents,
                                                  boolean tinyChestForcesTreasure, boolean hasJuzuBracelet,
                                                  boolean isEndless, boolean hasMimicInfestation) {
        if (preRollChances == null || preRollChances.size() < 4) {
            return Collections.emptyMap();
        }

        final int EVENT = 0;
        final int ELITE = 1;
        final int MONSTER = 2;
        final int SHOP = 3;
        final int TREASURE = 4;

        int[] roomResults = new int[100];
        Arrays.fill(roomResults, EVENT);

        int eliteSize = hasDeadlyEvents
                ? (int) (preRollChances.get(0) * 100.0F)
                : 0;
        int monsterSize = (int) (preRollChances.get(1) * 100.0F);
        int shopSize = (int) (preRollChances.get(2) * 100.0F);
        int treasureSize = (int) (preRollChances.get(3) * 100.0F);

        if (hasDeadlyEvents) {
            if (floorNumber < 6) {
                eliteSize = 0;
            }
            int fillStart = 0;
            fillRoomType(roomResults, fillStart, fillStart + eliteSize, ELITE);
            fillStart += eliteSize;
            fillRoomType(roomResults, fillStart, fillStart + eliteSize, ELITE);
            fillStart += eliteSize;

            fillRoomType(roomResults, fillStart, fillStart + monsterSize, MONSTER);
            fillStart += monsterSize;
            int shopFillStart = fillStart;
            if (isCurrentRoomShop) {
                shopFillStart = fillStart;
                shopSize = 0;
            }
            fillRoomType(roomResults, shopFillStart, shopFillStart + shopSize, SHOP);
            fillStart += shopSize;
            fillRoomType(roomResults, fillStart, fillStart + treasureSize, TREASURE);
        } else {
            int fillStart = 0;
            fillRoomType(roomResults, fillStart, fillStart + monsterSize, MONSTER);
            fillStart += monsterSize;

            int shopFillStart = fillStart;
            if (isCurrentRoomShop) {
                shopFillStart = fillStart;
                shopSize = 0;
            }
            fillRoomType(roomResults, shopFillStart, shopFillStart + shopSize, SHOP);
            fillStart += shopSize;

            fillRoomType(roomResults, fillStart, fillStart + treasureSize, TREASURE);
        }

        if (tinyChestForcesTreasure) {
            Arrays.fill(roomResults, TREASURE);
        } else if (hasJuzuBracelet) {
            for (int i = 0; i < roomResults.length; i++) {
                if (roomResults[i] == MONSTER) {
                    roomResults[i] = EVENT;
                }
            }
        }

        if (isEndless && hasMimicInfestation) {
            for (int i = 0; i < roomResults.length; i++) {
                if (roomResults[i] == TREASURE) {
                    roomResults[i] = hasJuzuBracelet ? EVENT : ELITE;
                }
            }
        }

        int eliteCount = 0;
        int monsterCount = 0;
        int shopCount = 0;
        int treasureCount = 0;
        int eventCount = 0;
        for (int result : roomResults) {
            switch (result) {
                case ELITE:
                    eliteCount++;
                    break;
                case MONSTER:
                    monsterCount++;
                    break;
                case SHOP:
                    shopCount++;
                    break;
                case TREASURE:
                    treasureCount++;
                    break;
                default:
                    eventCount++;
                    break;
            }
        }

        Map<String, Double> chances = new LinkedHashMap<>();
        int total = roomResults.length;
        chances.put("elite", (double) eliteCount / total);
        chances.put("monster", (double) monsterCount / total);
        chances.put("shop", (double) shopCount / total);
        chances.put("treasure", (double) treasureCount / total);
        chances.put("event", (double) eventCount / total);
        return chances;
    }

    static List<Map<String, Object>> buildPathHistory() {
        if (CardCrawlGame.metricData == null
                || CardCrawlGame.metricData.path_taken == null
                || CardCrawlGame.metricData.path_per_floor == null) {
            return new ArrayList<>();
        }
        return buildPathHistory(CardCrawlGame.metricData.path_taken, CardCrawlGame.metricData.path_per_floor);
    }

    static List<Map<String, Object>> buildPathHistory(List<String> selectedSymbols,
                                                     List<String> resolvedSymbols) {
        List<Map<String, Object>> result = new ArrayList<>();
        int length = Math.min(selectedSymbols.size(), resolvedSymbols.size());
        for (int i = 0; i < length; i++) {
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("floor", i + 1);
            entry.put("selected_symbol", selectedSymbols.get(i));
            entry.put("resolved_symbol", resolvedSymbols.get(i));
            result.add(entry);
        }
        return result;
    }

    private static void fillRoomType(int[] roomResults, int start, int end, int roomType) {
        int clampedStart = Math.min(99, start);
        int clampedEnd = Math.min(100, end);
        if (clampedStart < 0 || clampedEnd > roomResults.length || clampedStart >= clampedEnd) {
            return;
        }
        for (int i = clampedStart; i < clampedEnd; i++) {
            roomResults[i] = roomType;
        }
    }

    private static List<Map<String, Object>> convertCardGroup(ArrayList<AbstractCard> cards) {
        List<Map<String, Object>> list = new ArrayList<>();
        for (int i = 0; i < cards.size(); i++) {
            list.add(convertCardToJson(cards.get(i), i));
        }
        return list;
    }
    
    private static Map<String, Object> convertCardToJson(AbstractCard card, int index) {
        Map<String, Object> jsonCard = new HashMap<>();
        // Essential fields
        jsonCard.put("index", index);
        jsonCard.put("name", card.name);
        jsonCard.put("uuid", card.uuid.toString());
        jsonCard.put("id", card.cardID);
        jsonCard.put("type", card.type.name());
        jsonCard.put("cost", card.cost);
        jsonCard.put("cost_for_turn", card.costForTurn);
        jsonCard.put("target", card.target.name());
        jsonCard.put("rarity", card.rarity.name());
        jsonCard.put("is_bottled", card.inBottleFlame || card.inBottleLightning || card.inBottleTornado);
        jsonCard.put("can_upgrade", card.canUpgrade());

        // Upgrades
        // Always include this value so callers can distinguish an unupgraded
        // reward from a payload that omitted upgrade information.
        jsonCard.put("upgrades", card.timesUpgraded);
        jsonCard.put("misc", card.misc);

        // Playability (only valid in combat context really, but useful)
        if (AbstractDungeon.getMonsters() != null) {
            jsonCard.put("is_playable", card.canUse(AbstractDungeon.player, null));
        }

        // Exhaust
        if (card.exhaust) {
            jsonCard.put("exhausts", true);
        }

        // Master-deck instances often have damage/block == -1 until powers
        // are applied. Their permanent base values are already meaningful.
        addPermanentCardValues(jsonCard, card.baseDamage, card.baseBlock, card.baseMagicNumber);
        // Combat-adjusted values, when available.
        if (card.damage > 0) {
            jsonCard.put("damage", card.damage);
            if (card.baseDamage != card.damage) {
                jsonCard.put("base_damage", card.baseDamage);
            }
        }
        if (card.block > 0) {
            jsonCard.put("block", card.block);
            if (card.baseBlock != card.block) {
                jsonCard.put("base_block", card.baseBlock);
            }
        }
        if (card.magicNumber > 0) {
            jsonCard.put("magic_number", card.magicNumber);
            if (card.baseMagicNumber != card.magicNumber) {
                jsonCard.put("base_magic_number", card.baseMagicNumber);
            }
        }
        
        return jsonCard;
    }

    static void addPermanentCardValues(Map<String, Object> jsonCard, int damage, int block, int magic) {
        if (damage >= 0) jsonCard.put("base_damage", damage);
        if (block >= 0) jsonCard.put("base_block", block);
        if (magic >= 0) jsonCard.put("base_magic_number", magic);
    }

    private static Map<String, Object> convertMonsterToJson(AbstractMonster monster) {
        Map<String, Object> jsonMonster = new HashMap<>();
        jsonMonster.put("id", monster.id);
        jsonMonster.put("name", monster.name);
        jsonMonster.put("current_hp", monster.currentHealth);
        jsonMonster.put("max_hp", monster.maxHealth);
        jsonMonster.put("block", monster.currentBlock);
        jsonMonster.put("intent", monster.intent.name());
        
        // Move info (Damage intent)
        EnemyMoveInfo moveInfo = (EnemyMoveInfo)ReflectionHacks.getPrivate(monster, AbstractMonster.class, "move");
        if (moveInfo != null) {
            Map<String, Object> move = new HashMap<>();
            int intentDmg = (int)ReflectionHacks.getPrivate(monster, AbstractMonster.class, "intentDmg");
            // Use intentDmg if positive, otherwise baseDamage might be relevant
            int adjustedDamage = (moveInfo.baseDamage > 0) ? intentDmg : moveInfo.baseDamage;
            
            if (adjustedDamage > 0) {
                move.put("damage", adjustedDamage);
                int hits = moveInfo.isMultiDamage ? moveInfo.multiplier : 1;
                if (hits > 1) {
                    move.put("hits", hits);
                }
            }
            if (!move.isEmpty()) {
                jsonMonster.put("move", move);
            }
        }

        if (!monster.powers.isEmpty()) {
            jsonMonster.put("powers", convertCreaturePowersToJson(monster));
        }
        
        return jsonMonster;
    }

    private static List<Object> convertCreaturePowersToJson(AbstractCreature creature) {
        List<Object> powers = new ArrayList<>();
        for (AbstractPower power : creature.powers) {
            Map<String, Object> jsonPower = new HashMap<>();
            jsonPower.put("id", power.ID);
            jsonPower.put("name", power.name);
            if (power.amount != 0) {
                jsonPower.put("amount", power.amount);
            }
            powers.add(jsonPower);
        }
        return powers;
    }

    private static List<Object> convertRelicsToJson(ArrayList<AbstractRelic> relics) {
        List<Object> result = new ArrayList<>();
        for (AbstractRelic relic : relics) {
            Map<String, Object> jsonRelic = new HashMap<>();
            jsonRelic.put("id", relic.relicId);
            jsonRelic.put("name", relic.name);
            if (relic.counter >= 0) {
                jsonRelic.put("counter", relic.counter);
            }
            result.add(jsonRelic);
        }
        return result;
    }

    private static List<Object> convertPotionsToJson(ArrayList<AbstractPotion> potions) {
        List<Object> result = new ArrayList<>();
        for (AbstractPotion potion : potions) {
            Map<String, Object> jsonPotion = new HashMap<>();
            jsonPotion.put("id", potion.ID);
            jsonPotion.put("name", potion.name);
            
            if (potion instanceof PotionSlot) {
                jsonPotion.put("is_empty", true);
            } else {
                jsonPotion.put("can_use", potion.canUse());
                jsonPotion.put("can_discard", potion.canDiscard());
                if (potion.isThrown) {
                    jsonPotion.put("requires_target", true);
                }
            }
            result.add(jsonPotion);
        }
        return result;
    }
    
    private static List<Object> convertOrbsToJson(ArrayList<AbstractOrb> orbs) {
        List<Object> result = new ArrayList<>();
        for (AbstractOrb orb : orbs) {
            Map<String, Object> jsonOrb = new HashMap<>();
            jsonOrb.put("id", orb.ID);
            jsonOrb.put("name", orb.name); // Orbs usually have IDs like "Lightning", "Frost"
            if (orb.evokeAmount > 0) {
                jsonOrb.put("evoke", orb.evokeAmount);
            }
            if (orb.passiveAmount > 0) {
                jsonOrb.put("passive", orb.passiveAmount);
            }
            result.add(jsonOrb);
        }
        return result;
    }

    private static List<Map<String, Object>> convertMapNodesToJson() {
        List<Map<String, Object>> result = new ArrayList<>();
        if (AbstractDungeon.map == null) {
            return result;
        }

        for (ArrayList<MapRoomNode> row : AbstractDungeon.map) {
            for (MapRoomNode node : row) {
                if (node == null) {
                    continue;
                }

                Map<String, Object> jsonNode = new HashMap<>();
                jsonNode.put("x", node.x);
                jsonNode.put("y", node.y);
                jsonNode.put("symbol", node.getRoomSymbol(true));
                jsonNode.put("burning", node.hasEmeraldKey);
                jsonNode.put("lane_index_from_left", ChoiceScreenUtils.getMapNodeLaneIndexFromLeft(node));
                jsonNode.put("human_label", ChoiceScreenUtils.describeMapNodeForHuman(node));
                jsonNode.put("is_current", AbstractDungeon.currMapNode != null && node.x == AbstractDungeon.currMapNode.x && node.y == AbstractDungeon.currMapNode.y);

                List<Map<String, Object>> children = new ArrayList<>();
                for (ArrayList<MapRoomNode> targets : AbstractDungeon.map) {
                    for (MapRoomNode target : targets) {
                        if (target == null) {
                            continue;
                        }

                        boolean connected = node.isConnectedTo(target);
                        boolean wingedConnected = node.wingedIsConnectedTo(target);
                        if (!connected && !wingedConnected) {
                            continue;
                        }

                        Map<String, Object> edge = new HashMap<>();
                        edge.put("x", target.x);
                        edge.put("y", target.y);
                        edge.put("winged", !connected && wingedConnected);
                        children.add(edge);
                    }
                }
                jsonNode.put("children", children);

                result.add(jsonNode);
            }
        }

        return result;
    }

    private static Map<String, Object> convertCurrentMapNodeToJson() {
        Map<String, Object> current = new HashMap<>();
        if (AbstractDungeon.currMapNode == null) {
            return current;
        }

        current.put("x", AbstractDungeon.currMapNode.x);
        current.put("y", AbstractDungeon.currMapNode.y);
        current.put("symbol", AbstractDungeon.currMapNode.getRoomSymbol(true));
        current.put("lane_index_from_left", ChoiceScreenUtils.getMapNodeLaneIndexFromLeft(AbstractDungeon.currMapNode));
        current.put("human_label", ChoiceScreenUtils.describeMapNodeForHuman(AbstractDungeon.currMapNode));
        return current;
    }

    private static Map<String, Object> convertMapPositionToJson() {
        Map<String, Object> position = new HashMap<>();
        if (!AbstractDungeon.firstRoomChosen) {
            position.put("floor", 0);
            position.put("lane_index_from_left", 0);
            position.put("symbol", "");
            position.put("human_label", "起始选路界面（尚未选择起始房间）");
            return position;
        }
        if (AbstractDungeon.currMapNode == null) {
            return position;
        }

        position.put("floor", AbstractDungeon.currMapNode.y);
        position.put("lane_index_from_left", ChoiceScreenUtils.getMapNodeLaneIndexFromLeft(AbstractDungeon.currMapNode));
        position.put("symbol", AbstractDungeon.currMapNode.getRoomSymbol(true));
        position.put("human_label", ChoiceScreenUtils.describeMapNodeForHuman(AbstractDungeon.currMapNode));
        return position;
    }

    private static List<Map<String, Object>> convertCurrentMapChoicesToJson() {
        List<Map<String, Object>> result = new ArrayList<>();
        ArrayList<MapRoomNode> nodes = ChoiceScreenUtils.getMapScreenNodeChoices();
        MapRoomNode current = AbstractDungeon.currMapNode;

        for (int i = 0; i < nodes.size(); i++) {
            MapRoomNode node = nodes.get(i);
            Map<String, Object> jsonChoice = new HashMap<>();
            jsonChoice.put("choice_index", i);
            jsonChoice.put("x", node.x);
            jsonChoice.put("y", node.y);
            jsonChoice.put("symbol", node.getRoomSymbol(true));
            jsonChoice.put("burning", node.hasEmeraldKey);
            jsonChoice.put("lane_index_from_left", ChoiceScreenUtils.getMapNodeLaneIndexFromLeft(node));
            jsonChoice.put("human_label", ChoiceScreenUtils.describeMapNodeForHuman(node));

            boolean connected = current != null && current.isConnectedTo(node);
            boolean wingedConnected = current != null && current.wingedIsConnectedTo(node);
            jsonChoice.put("winged", !connected && wingedConnected);

            result.add(jsonChoice);
        }

        return result;
    }

    private static String renderMapAscii() {
        if (AbstractDungeon.map == null || AbstractDungeon.map.isEmpty()) {
            return "";
        }

        int maxRow = AbstractDungeon.map.size() - 1;
        int laneSpacing = 2;
        StringBuilder builder = new StringBuilder();

        for (int row = maxRow; row >= 0; row--) {
            ArrayList<MapRoomNode> rowNodes = ChoiceScreenUtils.getVisibleMapRowNodes(row);
            char[] nodeLine = createBlankMapLine(laneSpacing);
            writeFloorPrefix(nodeLine, row);
            for (MapRoomNode node : rowNodes) {
                int col = mapColumnForNode(node, laneSpacing);
                if (col >= 0 && col < nodeLine.length) {
                    nodeLine[col] = node.getRoomSymbol(true).charAt(0);
                }
            }
            builder.append(rstrip(nodeLine)).append("\n");

            if (row > 0) {
                char[] edgeLine = createBlankMapLine(laneSpacing);
                writeFloorSpacer(edgeLine);
                ArrayList<MapRoomNode> lowerRowNodes = ChoiceScreenUtils.getVisibleMapRowNodes(row - 1);
                for (MapRoomNode source : lowerRowNodes) {
                    for (MapRoomNode target : rowNodes) {
                        boolean connected = source.isConnectedTo(target) || source.wingedIsConnectedTo(target);
                        if (!connected) {
                            continue;
                        }
                        drawConnection(edgeLine, mapColumnForNode(source, laneSpacing), mapColumnForNode(target, laneSpacing));
                    }
                }
                builder.append(rstrip(edgeLine)).append("\n");
            }
        }

        return builder.toString().trim();
    }

    private static char[] createBlankMapLine(int laneSpacing) {
        int width = 5 + (7 * laneSpacing) + 4;
        char[] line = new char[width];
        for (int i = 0; i < width; i++) {
            line[i] = ' ';
        }
        return line;
    }

    private static void writeFloorPrefix(char[] line, int row) {
        String label = String.format("%2d  ", row);
        for (int i = 0; i < label.length() && i < line.length; i++) {
            line[i] = label.charAt(i);
        }
    }

    private static void writeFloorSpacer(char[] line) {
        String label = "    ";
        for (int i = 0; i < label.length() && i < line.length; i++) {
            line[i] = label.charAt(i);
        }
    }

    private static int mapColumnForNode(MapRoomNode node, int laneSpacing) {
        return 4 + (node.x * laneSpacing);
    }

    private static void drawConnection(char[] line, int sourceCol, int targetCol) {
        if (sourceCol < 0 || targetCol < 0) {
            return;
        }

        int min = Math.min(sourceCol, targetCol);
        int max = Math.max(sourceCol, targetCol);
        if (sourceCol == targetCol) {
            if (sourceCol >= 0 && sourceCol < line.length) {
                line[sourceCol] = '|';
            }
            return;
        }

        char ch = sourceCol < targetCol ? '/' : '\\';
        for (int col = min + 1; col < max; col++) {
            if (col >= 0 && col < line.length && line[col] == ' ') {
                line[col] = ch;
            }
        }
    }

    private static String rstrip(char[] chars) {
        int end = chars.length;
        while (end > 0 && chars[end - 1] == ' ') {
            end--;
        }
        return new String(chars, 0, end);
    }
}
