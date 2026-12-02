//
// Created by gamerpuppy on 7/4/2021.
//

#include "combat/BattleContext.h"
#include "combat/CharacterSelection.h"
#include "combat/ExecutionBudget.h"
#include "combat/CharacterCards.h"
#include "game/GameContext.h"
#include "game/Game.h"

using namespace sts;

namespace sts {
    thread_local BattleContext *g_debug_bc;
}


// assume all bc fields have just been initialized by in class member initializers
void BattleContext::init(const GameContext &gc) {
    lastCardType=CardType::INVALID;
    mantraGained=0;
    init(gc, gc.info.encounter, false);
}

void BattleContext::init(const GameContext &gc, MonsterEncounter encounterToInit, bool allowInvalidEncounter) {
    this->partialInitOne(gc, encounterToInit);

    monsters.init(*this, encounterToInit, allowInvalidEncounter);
    if (gc.map->burningEliteX == gc.curMapNodeX && gc.map->burningEliteY == gc.curMapNodeY) {
        monsters.applyEmeraldEliteBuff(*this, gc.map->burningEliteBuff, gc.act);
    }

    this->partialInitTwo(gc);

    initRelics(gc);
    player.energy += player.energyPerTurn;

    executeActions();
}

void BattleContext::partialInitOne(const GameContext &gc, MonsterEncounter encounterToInit) {
    undefinedBehaviorEvoked = false;
    haveUsedDiscoveryAction = false;
    powersPlayedThisCombat = 0;
    lastCardType=CardType::INVALID;lastDrawnCardType=CardType::INVALID;mantraGained=0;
    nightmareCard=CardInstance();masterDeck.clear();masterDeckKnown=true;
    for(int i=0;i<gc.deck.size();++i)masterDeck.emplace_back(gc.deck.cards[i]);
    cardRng=gc.cardRng;cardRngKnown=true;
    seed = gc.seed;
    floorNum = gc.floorNum;
    encounter = encounterToInit;

    auto startRandom = Random(gc.seed+gc.floorNum);
    aiRng = startRandom;
    monsterHpRng = startRandom;
    shuffleRng = startRandom;
    cardRandomRng = startRandom;
    miscRng = gc.miscRng;
    potionRng = gc.potionRng;

    ascension = gc.ascension;
    outcome = Outcome::UNDECIDED;
    inputState = InputState::EXECUTING_ACTIONS;
    miscBits.reset();

    monsterTurnIdx = 6;
    skipMonsterTurn = false;
    turnHasEnded = false;
    isBattleOver = false;

    actionQueue.clear();
    cardQueue.clear();

    potionCount = gc.potionCount;
    potionCapacity = gc.potionCapacity;
    potions = gc.potions;

    player.curHp = gc.curHp;
    player.maxHp = gc.maxHp;
    player.gold = gc.gold;
    player.cc = gc.cc;
}

void BattleContext::partialInitTwo(const GameContext &gc) {
    player.cardDrawPerTurn = 5;
    if (gc.hasRelic(R::SNECKO_EYE)) {
        player.cardDrawPerTurn += 2;
    }
    if (gc.relics.has(R::RING_OF_THE_SERPENT)) {
        player.cardDrawPerTurn += 1;
    }
    //addToBot(Actions::DrawCards(player.cardDrawPerTurn));

    if (gc.cc == CharacterClass::DEFECT) {
        player.orbSlots = 3;
    }

    cards.init(gc, *this);
}

// this doesnt apply powers in order, so if that matters in the future all relics will have to be sorted
void BattleContext::initRelics(const GameContext &gc) {
    player.relicBits0 = gc.relics.relicBits0;
    player.relicBits1 = gc.relics.relicBits1;
    player.relicBits2 = gc.relics.relicBits2;

    fixed_list<RelicId, 4> atBattleStartPreDraw;
    fixed_list<RelicId, 8> atBattleStart;
    fixed_list<RelicId, 2> atTurnStartPostDraw;

    auto room = gc.curRoom;

    auto &p = player;

    for (const auto &r : gc.relics.relics) {
        switch (r.id) {

            case R::HOLY_WATER:
            case R::NINJA_SCROLL:
            case R::PURE_WATER:
            case R::TOOLBOX:
                atBattleStartPreDraw.push_back(r.id);
                break;

            case R::BAG_OF_MARBLES:
            case R::BAG_OF_PREPARATION:
            case R::CLOCKWORK_SOUVENIR:
            case R::GREMLIN_VISAGE:
            case R::RED_MASK:
            case R::RING_OF_THE_SNAKE:
            case R::TWISTED_FUNNEL:
                atBattleStart.push_back(r.id);
                break;

            case R::MARK_OF_PAIN:
                ++p.energyPerTurn;
                atBattleStart.push_back(r.id);
                break;

            case R::GAMBLING_CHIP:
            case R::WARPED_TONGS:
                atTurnStartPostDraw.push_back(r.id);
                break;

            case R::AKABEKO:
                p.buff<PS::VIGOR>(8);
                break;

            case R::BRIMSTONE:
                p.buff<PS::STRENGTH>(2);
                for (int i = 0; i < monsters.monsterCount; ++i) {
                    Monster &m = monsters.arr[i];
                    if (m.isTargetable()) {
                        m.buff<MS::STRENGTH>(1);
                    }
                }
                break;

            case R::ECTOPLASM:
                p.energyPerTurn++;
                break;

            case R::ENCHIRIDION: {
                const auto cardId = getTrulyRandomCardInCombat(cardRandomRng, p.cc, CardType::POWER);
                CardInstance c(cardId);
                c.setCostForTurn(0);
                addToBot( Actions::MakeTempCardInHand(c) );
                break;
            }

            case R::HAPPY_FLOWER:
                player.happyFlowerCounter = r.data + 1;
                if (player.happyFlowerCounter == 3) {
                    ++player.energy;
                    player.happyFlowerCounter = 0;
                }
                break;

            case R::INCENSE_BURNER:
                p.incenseBurnerCounter = r.data;
                if (++p.incenseBurnerCounter == 6) {
                    p.incenseBurnerCounter = 0;
                    p.buff<PS::INTANGIBLE>(1);
                }
                break;

            case R::INK_BOTTLE:
                p.inkBottleCounter = r.data;
                break;

            case R::INSERTER:
                if (r.data) {
                    p.inserterCounter = 0;
                    p.increaseOrbSlots(1);
                } else {
                    p.inserterCounter = 1;
                }
                break;

            case R::LIZARD_TAIL:
                p.setHasRelic<R::LIZARD_TAIL>(r.data);
                break;

            case R::NUNCHAKU:
                p.nunchakuCounter = r.data;
                break;

            case R::OMAMORI:
                p.setHasRelic<R::OMAMORI>(r.data);
                p.omamoriCounter = r.data;
                break;

            case R::PEN_NIB:
                if (r.data == 9) {
                    p.buff<PS::PEN_NIB>(1);
                    p.penNibCounter = -1;
                } else {
                    p.penNibCounter = r.data;
                }
                break;

            case R::PHILOSOPHERS_STONE:
                for (int i = 0; i < monsters.monsterCount; ++i) {
                    auto &m = monsters.arr[i];
                    m.buff<MS::STRENGTH>(1);
                }
                p.energyPerTurn++;
                break;

            case R::RUNIC_DOME:
                p.energyPerTurn++;
                break;

            case R::SNECKO_EYE:
                p.debuff<PS::CONFUSED>(1);
                break;

            case R::SOZU:
                p.energyPerTurn++;
                break;

            case R::SUNDIAL:
                p.sundialCounter = r.data;
                break;

            case R::VELVET_CHOKER:
                p.energyPerTurn++;
                break;

            case R::ANCHOR:
                p.block += 10;
                break;

            case R::ANCIENT_TEA_SET:
                if (gc.lastRoom == Room::REST) {
                    p.gainEnergy(2);
                }
                break;

            case R::BLOOD_VIAL:
                p.heal(2); // todo not correct
                break;

            case R::BRONZE_SCALES:
                p.buff<PS::THORNS>(3);
                break;

            case R::BUSTED_CROWN:
                p.energyPerTurn++;
                break;

            case R::COFFEE_DRIPPER:
                p.energyPerTurn++;
                break;

            case R::CRACKED_CORE:
                p.channelOrb(*this, Orb::LIGHTNING);
                break;

            case R::CURSED_KEY:
                p.energyPerTurn++;
                break;

            case R::DAMARU:
                p.buff<PS::MANTRA>(1);
                break;

            case R::DATA_DISK:
                p.buff<PS::FOCUS>(1);
                break;

            case R::DU_VU_DOLL:
                p.buff<PS::STRENGTH>(r.data);
                break;

            case R::FOSSILIZED_HELIX:
                p.buff<PS::BUFFER>(1);
                break;

            case R::FUSION_HAMMER:
                p.energyPerTurn++;
                break;

            case R::GIRYA:
                p.buff<PS::STRENGTH>(r.data);
                break;

            case R::LANTERN:
                p.gainEnergy(1);
                break;

            case R::MUTAGENIC_STRENGTH: // this appears to be applied before clockwork if it was acquired first
                p.buff<PS::STRENGTH>(3);
                p.debuff<PS::LOSE_STRENGTH>(3);
                break;

            case R::NEOWS_LAMENT: // remember to decrement somewhere else
                if (r.data > 0) {
                    for (int i = 0; i < monsters.monsterCount; ++i) {
                        Monster &m = monsters.arr[i];
                        m.curHp = 1;
                    }
                }
                break;

            case R::NUCLEAR_BATTERY:
                p.channelOrb(*this, Orb::PLASMA);
                break;

            case R::ODDLY_SMOOTH_STONE:
                p.buff<PS::DEXTERITY>(1);
                break;

            case R::PANTOGRAPH:
                if (room == Room::BOSS) {
                    p.heal(25);
                }
                break;

            case R::PRESERVED_INSECT:
                if (room == Room::ELITE) {
                    for (int i = 0; i < monsters.monsterCount; ++i) {
                        Monster &m = monsters.arr[i];
                        m.curHp = static_cast<int>(m.maxHp * .75);
                    }
                }
                break;

            case R::RING_OF_THE_SERPENT:
                // now handled in battlecontext init
//                p.cardDrawPerTurn++;
                break;

            case R::RUNIC_CAPACITOR:
                p.increaseOrbSlots(3);
                break;

            case R::SLAVERS_COLLAR:
                if (room == Room::ELITE || room == Room::BOSS) { // todo this needs to be set by eliteTrigger maybe?
                    p.energyPerTurn++;
                }
                break;

            case R::SLING_OF_COURAGE:
                if (room == Room::ELITE) {
                    p.buff<PS::STRENGTH>(2);
                }
                break;

            case R::SYMBIOTIC_VIRUS:
                p.channelOrb(*this, Orb::DARK);
                break;

            case R::TEARDROP_LOCKET:
                p.changeStance<Stance::CALM>();
                break;

            case R::THREAD_AND_NEEDLE:
                p.buff<PS::PLATED_ARMOR>(4);
                break;

            case R::VAJRA:
                p.buff<PS::STRENGTH>(1);
                break;

            default:
                break;
        }
    }

    // todo maybe move this to proper place -nvm drawCards is added below this
    for (auto r : atBattleStartPreDraw) {
        switch (r) {
            case R::HOLY_WATER:
                addToBot(Actions::MakeTempCardInHand(CardId::MIRACLE, false, 3));
                break;

            case R::NINJA_SCROLL:
                addToBot(Actions::MakeTempCardInHand(CardId::SHIV, false, 3) );
                break;

            case R::PURE_WATER:
                addToBot(Actions::MakeTempCardInHand(CardId::MIRACLE, false, 1));
                break;

            case R::TOOLBOX:
                addToBot( Actions::ToolboxAction() );
                break;

            default:
                break;
        }
    }

    addToBot( Actions::DrawCards(p.cardDrawPerTurn) );

    for (auto r : atBattleStart) {
        switch (r) {
            case R::BAG_OF_MARBLES:
                addToBot( Actions::DebuffAllEnemy<MS::VULNERABLE>(1, false) );
                break;

            case R::BAG_OF_PREPARATION:
                addToBot( Actions::DrawCards(2) );
                break;

            case R::CLOCKWORK_SOUVENIR:
                addToBot( Actions::BuffPlayer<PS::ARTIFACT>(1) );
                break;

            case R::GREMLIN_VISAGE:
                p.debuff<PS::WEAK>(1);
                break;

            case R::MARK_OF_PAIN:
                addToBot( Actions::MakeTempCardInDrawPile( {CardId::WOUND}, 2, true) );
                break;

            case R::RED_MASK:
                addToBot( Actions::DebuffAllEnemy<MS::WEAK>(1) );
                break;

            case R::RING_OF_THE_SNAKE:
                addToBot( Actions::DrawCards(2) );
                break;

            case R::TWISTED_FUNNEL:
                addToBot( Actions::DebuffAllEnemy<MS::POISON>(4) );
                break;

            default:
                break;
        }
    }

    if (gc.hasRelic(R::MERCURY_HOURGLASS)) {
        addToBot( Actions::DamageAllEnemy(3) );
    }

    if (gc.hasRelic(R::RED_SKULL) && gc.curHp <= gc.maxHp / 2) {
        p.buff<PS::STRENGTH>(3);
    }

    for (auto r : atTurnStartPostDraw) {
        switch (r) {
            case R::GAMBLING_CHIP:
                addToBot( Actions::GambleAction() );
                break;

            case R::WARPED_TONGS:
                addToBot( Actions::UpgradeRandomCardAction() );
                break;

            default:
                break;
        }
    }

    // ** OnStartOfTurn ** ORBS todo
    //RelicCables -> OnStartOfTurn again for orb 0
}

void BattleContext::exitBattle(GameContext &g) const {
    // do this first so that darkstone periapt is overridden by curHp and maxHp are set afterwards
    const auto &m = monsters.arr[0];
    if (!headlessRngKnown && m.id == MonsterId::WRITHING_MASS && m.miscInfo) {
        if (player.hasRelic<R::OMAMORI>()) {
            --g.relics.getRelicValueRef(RelicId::OMAMORI);
        } else {
            g.deck.obtain(g, CardId::PARASITE);

        }
    }

    g.potionCount = potionCount;
    g.potions = potions;

    // not sure its really necessary to sync these every time, (i believe colosseum is the only time two battles occur on the same floor)
    g.aiRng = aiRng;
    g.cardRandomRng = cardRandomRng;
    g.miscRng = miscRng;
    if(cardRngKnown)g.cardRng=cardRng;
    g.monsterHpRng = monsterHpRng;
    g.potionRng = potionRng;
    g.shuffleRng = shuffleRng;

    g.curHp = player.curHp;
    g.maxHp = player.maxHp;
    g.gold = player.gold;

    // Self Repair: heal at the end of combat (victory only)
    if (outcome == Outcome::PLAYER_VICTORY && player.hasStatus<PS::SELF_REPAIR>()) {
        g.playerHeal(player.getStatus<PS::SELF_REPAIR>());
    }


    // todo lesson learned bitset

    // relic counters
    updateRelicsOnExit(g);

    // cards
    updateCardsOnExit(g.deck);

    g.info.stolenGold = 0;
    if (requiresStolenGoldCheck()) {
        for (int i = 0; i < monsters.monsterCount; ++i) {
            const auto &m = monsters.arr[i];

            const bool canHaveStolenGold = m.id == MonsterId::LOOTER || m.id == MonsterId::MUGGER;
            const bool escaped = m.curHp > 0 && (m.moveHistory[0] == MMID::LOOTER_ESCAPE ||
                                                 m.moveHistory[0] == MMID::MUGGER_ESCAPE);

            if (canHaveStolenGold && !escaped) {
                g.info.stolenGold += m.miscInfo;
            }
        }
    }

    if (outcome == Outcome::PLAYER_LOSS) {
        g.outcome = GameOutcome::PLAYER_LOSS;
    } else {
        // player victory
        g.regainControl();
    }

    BattleContext::sum += g.curHp + g.maxHp + g.gold + g.act
            + g.ascension + g.floorNum + potionRng.counter + cardRandomRng.counter;
}

void BattleContext::updateRelicsOnExit(GameContext &g) const {
    for (auto &r : g.relics.relics) {
        switch (r.id) {
            case RelicId::HAPPY_FLOWER:
                r.data = player.happyFlowerCounter;
                break;

            case RelicId::INCENSE_BURNER:
                r.data = player.incenseBurnerCounter;
                break;

            case RelicId::INK_BOTTLE:
                r.data = player.inkBottleCounter;
                break;

            case RelicId::INSERTER:
                r.data = player.inserterCounter;
                break;

            case RelicId::NEOWS_LAMENT:
                if (r.data > 0) {
                    --r.data;
                }
                break;

            case RelicId::NUNCHAKU:
                r.data = player.nunchakuCounter;
                break;

            case RelicId::PEN_NIB:
                // possible bug
                if (player.penNibCounter == -1) {
                    r.data = 9;
                } else {
                    r.data = player.penNibCounter;
                }
                break;

            case RelicId::SUNDIAL:
                r.data = player.sundialCounter;
                break;

            case RelicId::LIZARD_TAIL:
                if (!player.hasRelic<R::LIZARD_TAIL>()) {
                    r.data = 0;
                }
                break;

            case RelicId::BURNING_BLOOD:
                if (outcome == Outcome::PLAYER_VICTORY) {
                    g.playerHeal(6);
                }
                break;

            case RelicId::BLACK_BLOOD:
                if (outcome == Outcome::PLAYER_VICTORY) {
                    g.playerHeal(12);
                }
                break;

            case RelicId::MEAT_ON_THE_BONE:
                if (outcome == Outcome::PLAYER_VICTORY && g.curHp <= g.maxHp / 2) {
                    g.playerHeal(12);
                }
                break;

            default:
                break;
        }

    }
}

void cardOnExit(const CardInstance &c, Deck &deck) {
    const auto isDeckCard = c.uniqueId < deck.size();
    if (!isDeckCard) {
        return;
    }

    const auto deckIdx = c.uniqueId;
    auto &deckCard = deck.cards[deckIdx];

    if (c.getId() == CardId::RITUAL_DAGGER) {
        deckCard.misc = c.specialData;
    }

    // todo
//    if (c.getId() == CardId::GENETIC_ALGORITHM) {
//        deckCard.misc = c.specialData;
//    }
}

void BattleContext::updateCardsOnExit(Deck &deck) const {
    if(masterDeckKnown && masterDeck.size()==static_cast<std::size_t>(deck.size())) {
        for(int i=0;i<deck.size();++i)if(masterDeck[i].id==deck.cards[i].getId())
            while(deck.cards[i].getUpgraded()<masterDeck[i].getUpgradeCount() && deck.cards[i].canUpgrade())deck.upgrade(i);
    }
    for (const auto &c : cards.drawPile) {
        cardOnExit(c, deck);
    }

    for (const auto &c : cards.discardPile) {
        cardOnExit(c, deck);
    }

    for (const auto &c : cards.exhaustPile) {
        cardOnExit(c, deck);
    }

    for (int i = 0; i < cards.cardsInHand; ++i) {
        cardOnExit(cards.hand[i], deck);
    }

//    if (curCardQueueItem)

}


void BattleContext::setRequiresStolenGoldCheck(bool value) {
    miscBits.set(0, value);
}

bool BattleContext::requiresStolenGoldCheck() const {
    return miscBits.test(0);
}

int BattleContext::getMonsterTurnNumber() const {
    return turn+1; // todo;
}

void BattleContext::setState(InputState s) {
    inputState = s;
}

void BattleContext::addToTop(const Action &a) {
    actionQueue.pushFront(a);
}

void BattleContext::addToBot(const Action &a) {
    actionQueue.pushBack(a);
}

// todo remove or replace other method that does this
void BattleContext::addToTopCard(CardQueueItem item) {
    cardQueue.pushFront(item);
}

void BattleContext::addToBotCard(CardQueueItem item) {
    cardQueue.pushBack(item);
}

void BattleContext::checkCombat() {
    if (outcome == Outcome::PLAYER_VICTORY) {
        clearPostCombatActions();
    }
}

void BattleContext::clearPostCombatActions() {
    // todo?
    cleanCardQueue(); // this is actually done when monsters are damaged but we can do here?
    actionQueue.clearOnCombatVictory();
}

void BattleContext::cleanCardQueue() {
    // todo
    // not sure where this matters, as we don't queue more than 1 item at a time in the hand
}

bool BattleContext::isCardPlayAllowed() const {
    if (player.hasRelic<R::VELVET_CHOKER>() && player.cardsPlayedThisTurn >= 6) {
        return false;
    }

    if (cards.handNormalityCount && player.cardsPlayedThisTurn >= 3) {
        return false;
    }

    return true;
}

void BattleContext::executeActions() {
    // todo find a place for checking where card queue is empty and player doesn't have control for calling onEndingTurn
    ++sum;
    g_debug_bc = this;

    while (true)
    {
        checkExecutionBudget();
        if (++loopCount > 1000000 || monsters.monstersAlive < 0 || turn > 500) {
            // something went wrong
            if (turn > 500) {
                outcome = Outcome::PLAYER_LOSS;
                break;
            }

            std::cerr << seed << std::endl;
            std::cerr << *this << '\n';
            throw std::runtime_error("combat_executor_loop_limit");
        }

        if (inputState != InputState::EXECUTING_ACTIONS) {
            break;
        }

        if (outcome == Outcome::PLAYER_LOSS) {
            break;
        }

        if (!actionQueue.isEmpty()) {
            // do a action
            auto a = actionQueue.popFront();
            if(!a) throw std::runtime_error("empty_combat_action:card="+std::to_string(int(curCardQueueItem.card.id))+":turn="+std::to_string(turn)+":front="+std::to_string(actionQueue.front)+":back="+std::to_string(actionQueue.back)+":size="+std::to_string(actionQueue.size));
            a(*this);
            continue;
        }

        if (outcome != Outcome::UNDECIDED) {
            break;
        }

        if (!cardQueue.isEmpty()) {
            // play a card queue item
            auto item = cardQueue.popFront();
            playCardQueueItem(item);
            continue;
        }

        // An empty deck is not terminal: potions, orbs and powers can still win.
        // Resolve real outcomes normally; search budgets bound losing rollouts.

        if (monsterTurnIdx < monsters.monsterCount) {
            // do a monster turn
            monsters.doMonsterTurn(*this);
            continue;
        }
        monsters.skipTurn.reset();

        if (outcome != Outcome::UNDECIDED) {
            break;
        }

        if (turnHasEnded) {
            // after all monster turns
            afterMonsterTurns();
            continue;

        }

        if (endTurnQueued) {
            endTurnQueued = false;
            onTurnEnding();
            continue;

        }

        if (player.hasRelic<R::UNCEASING_TOP>()) {
            // turn cannot have ended here
#ifdef sts_asserts
            assert(!endTurnQueued);
            assert(actionQueue.isEmpty());
            assert(cardQueue.isEmpty());
#endif

            if (cards.cardsInHand == 0) {
                drawCards(1);
                // DrawCards may schedule EmptyDeckShuffle and a later draw.
                // Do not publish PLAYER_NORMAL with these effects still pending.
                if(!actionQueue.isEmpty())continue;
            }
        }

        setState(InputState::PLAYER_NORMAL);
        break;
    }
}

void BattleContext::playCardQueueItem(CardQueueItem playItem) {
    // if c is null callEndOfTurnActions()
    // if cardQueueSize is 1 and carditem is endTurnAutoplay diable unceasing top

    curCardQueueItem = playItem;
    auto &item = curCardQueueItem;
    auto &c = item.card;

    if (item.isEndTurn) {
        // the game removes this card from limbo - don't think necessary
        callEndOfTurnActions();
        return;
    }


    // if cardQueueItem random target, assign a target
    if (item.randomTarget) {
        item.target = monsters.getRandomMonsterIdx(cardRandomRng);
    }

    if (headlessRngKnown && item.purgeOnUse && item.autoplay && item.triggerOnUse && c.requiresTarget()
            && item.target>=0 && item.target<monsters.monsterCount && !monsters.arr[item.target].isTargetable()
            && isCardPlayAllowed()) {
        const auto &target=monsters.arr[item.target];
        // The Java pre-play gate rejects a dying target before it counts
        // the card. A half-dead target is not dying in Java.
        if (target.isHalfDead() || !target.isDying()) {
            ++player.cardsPlayedThisTurn;
            if(c.getType()==CardType::ATTACK)++player.attacksPlayedThisTurn;
            if(c.getType()==CardType::SKILL)++player.skillsPlayedThisTurn;
            lastCardType=c.getType();
        }
        return;
    }

//    bool canPlayCard = false; // not really sure what this is used for
    // A replay goes through the action manager's play limit again.
    const bool canUseCard = (!headlessRngKnown && item.purgeOnUse)
        || (item.triggerOnUse && (!headlessRngKnown || isCardPlayAllowed())
            && c.canUse(*this, item.target, item.autoplay)
            && (!c.requiresTarget() || monsters.arr[item.target].isTargetable()));
    if (canUseCard) { // not sure if this is correct,
//        canPlayCard = true; // what is this for......

        if (c.isFreeToPlay(*this)) { // what the fuck
            c.freeToPlayOnce = true;
        }

        // Desktop selects its target through CardCommand (which turns the
        // player). Headless GameKernel only enqueues CardQueueItem.
        if (c.requiresTarget() && !item.autoplay && !item.purgeOnUse && !headlessRngKnown) {
            player.lastTargetedMonster = item.target;
        }

        if (!c.requiresTarget() || monsters.arr[item.target].isTargetable()) { // this is redundant right???? -> no i think echo form abilities can queue a card with invalid target
            useCard();
        }

    } else if (headlessRngKnown && item.autoplay && item.triggerOnUse) {
        // GameActionManager cleans up an unplayable autoplay card via
        // UseCardAction(dontTriggerOnUseCard), without counting it as played.
        item.triggerOnUse = false;
        item.exhaustOnUse |= c.doesExhaust();
        addToBot(Actions::OnAfterCardUsed());
        return;
    }

    if (!item.triggerOnUse) {
        useNoTriggerCard(); // for burn, decay, doubt, regret and shame,
    }
}

void BattleContext::useCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;
    const int paidCost = c.costForTurn;
    const bool spendEnergy = paidCost > 0
        && !c.isFreeToPlay(*this)
        && !item.autoplay
        && !(player.hasStatus<PS::CORRUPTION>() && c.getType() == CardType::SKILL);

    item.exhaustOnUse |= c.doesExhaust();
    ++player.cardsPlayedThisTurn;

    switch (c.getType()) {
        case CardType::ATTACK:
            useAttackCard();
            onUseAttackCard();
            break;

        case CardType::SKILL:
            useSkillCard();
            onUseSkillCard();
            if (player.hasStatus<PS::CORRUPTION>()) {
                item.exhaustOnUse = true;
            }
            break;

        case CardType::POWER:
            usePowerCard();
            onUsePowerCard();
            break;

        case CardType::STATUS:
        case CardType::CURSE:
            onUseStatusOrCurseCard();
            break;

        default:
            // unreachable
            break;
    }

    addToBot(Actions::OnAfterCardUsed());
    triggerOnOtherCardPlayed(c);
    lastCardType=c.getType();

    if (!item.purgeOnUse) { // todo change to checking the card queue item
        cards.removeFromHandById(c.uniqueId);
        if (spendEnergy) {
            player.useEnergy(paidCost);
        }
    }
}

void BattleContext::useNoTriggerCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    switch (c.id) {
        case CardId::BURN:
            addToTop( Actions::DamagePlayer(c.isUpgraded() ? 4 : 2, true));
            break;

        case CardId::DECAY:
            addToTop( Actions::DamagePlayer(2, true));
            break;

        case CardId::DOUBT:
            player.debuff<PS::WEAK>(1, true);
            break;

        case CardId::REGRET:
            addToTop( Actions::PlayerLoseHp(item.regretCardCount, true));
            break;

        case CardId::SHAME:
            // todo this is fixed just test -> this and doubt are bugged if you are already weak i think. because the apply power action does not create a new power and justapplied is not set to true
            player.debuff<PS::FRAIL>(1, true);
            break;


        default:
            // this can actually be called on any card now because of time warp power

//#ifdef sts_asserts
//            assert(false);
//#endif // sts_asserts
            break;
    }

    cards.removeFromHandById(c.uniqueId);
    addToBot(Actions::DiscardNoTriggerCard()); // todo what if havoc plays one of these
}

void BattleContext::useAttackCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    const auto t = item.target;
    const bool up = c.isUpgraded();

    // todo test vigor with multi attacks and necro/double tap
    switch (c.getId()) {
        case CardId::STRIKE_RED:
        case CardId::STRIKE_BLUE:
        case CardId::STRIKE_GREEN:
        case CardId::STRIKE_PURPLE: {
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 9 : 6)) );
            break;
        }

        case CardId::ANGER: {
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 8 : 6)) );
            auto copy=headlessRngKnown?c:CardInstance(CardId::ANGER,up);
            copy.retain=false;copy.forcedExhaust=false;
            // MakeTempCardInDiscardAction keeps the stat-equivalent copy's
            // temporary cost, unlike the played original's discard cleanup.
            addToBot( Actions::MakeTempCardInDiscard(copy,1) );
            break;
        }

        case CardId::BASH:
            // technically calculate attack damage is called first, keep note if we optimize addToBot later
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 8)) );
            addToBot( Actions::DebuffEnemy<MS::VULNERABLE>(t, up ? 3 : 2, false) );
            break;

        case CardId::BITE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 8 : 7)) );
            addToBot( Actions::HealPlayer(up ? 3 : 2) );
            break;

        case CardId::BODY_SLAM:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, player.block)) );
            break;

        case CardId::BLOOD_FOR_BLOOD:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 22 : 18)) );
            break;

        case CardId::BLUDGEON:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 42 : 32)) );
            break;

        case CardId::CARNAGE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 28 : 20)) );
            break;

        case CardId::CLASH:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 18 : 14)) );
            break;

        case CardId::CLEAVE:  {
            int baseDamage = (up ? 11 : 8) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::AttackAllEnemy(baseDamage) );
            break;
        }

        case CardId::CLOTHESLINE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 14 : 12)) );
            addToBot( Actions::DebuffEnemy<MS::WEAK>(t, up ? 3 : 2, false) );
            break;

        case CardId::DRAMATIC_ENTRANCE: {
            int baseDamage = (up ? 12 : 8) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::AttackAllEnemy(baseDamage) );
            break;
        }

        case CardId::DROPKICK:
            addToBot( Actions::DropkickAction(t) );
            break;

        case CardId::FEED:
            addToBot( Actions::FeedAction(t, calculateCardDamage(c, t, up ? 12 : 10), up) );
            break;

        case CardId::FIEND_FIRE:
            addToBot( Actions::FiendFireAction(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            break;

        case CardId::FLASH_OF_STEEL:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 6 : 3)) );
            addToBot( Actions::DrawCards(1) );
            break;

        case CardId::HAND_OF_GREED:
            addToBot( Actions::HandOfGreedAction(t, calculateCardDamage(c, t, up ? 25 : 20), up) );
            break;

        case CardId::HEADBUTT:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 12 : 9)) );
            addToBot( Actions::HeadbuttAction() );
            break;

        case CardId::HEAVY_BLADE: {
            const int dmg1 = 14 + ((up ? 4 : 2) * player.getStatus<PS::STRENGTH>());
            const int dmg2 = calculateCardDamage(c, t, dmg1);
            addToBot( Actions::AttackEnemy(t, dmg2) );
            break;
        }

        case CardId::HEMOKINESIS:
            //  attack enemy should recalculate damage, because we can lose hp and therefore gain strength before the dmg, need to test
           // actually no i dont think that is true ^^
            addToBot( Actions::PlayerLoseHp(2, true) );
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 20 : 15)) );
            break;

        case CardId::IMMOLATE: {
            int baseDamage = (up ? 28 : 21) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::AttackAllEnemy(baseDamage) );
            addToBot( Actions::MakeTempCardInDiscard({CardId::BURN}, 1) );
            break;
        }

        case CardId::IRON_WAVE: {
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 7 : 5)) );
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 7 : 5)) );
            break;
        }

        case CardId::MIND_BLAST: {
            const auto damage = calculateCardDamage(c, t, static_cast<int>(cards.drawPile.size()));
            addToBot( Actions::AttackEnemy(t, damage) );
            break;
        }

        case CardId::PERFECTED_STRIKE: {
            // hack because we calculate strikeCount while non purge cards are still in hand.
            int count = cards.strikeCount;
            if (headlessRngKnown) {
                // Only these three groups count. Distilled Chaos can put several
                // Strike-tagged cards in limbo before the first one is played.
                count = 0;
                for (int i=0; i<cards.cardsInHand; ++i) count += cards.hand[i].isStrikeCard();
                for (const auto &pile : {&cards.drawPile, &cards.discardPile})
                    for (const auto &card : *pile) count += card.isStrikeCard();
            }
            const int strikeDmg = count * (up ? 3 : 2);
            const int baseDamage = 6 + strikeDmg;
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, baseDamage)) );
            break;
        }

        case CardId::POMMEL_STRIKE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 9)) );
            addToBot( Actions::DrawCards(up  ? 2 : 1) );
            break;

        case CardId::PUMMEL: {
            const auto attackCount = up ? 5 : 4;
            const auto damage = calculateCardDamage(c, t, 2);
            for (int i = 0; i < attackCount; ++i) {
                addToBot( Actions::AttackEnemy(t, damage) );
            }
            break;
        }

        case CardId::RAMPAGE: { // todo doubled card damage is changed by the first
            const int damage = calculateCardDamage(c, t, 8+c.specialData);
            addToBot( Actions::AttackEnemy(t, damage) );

            if (item.purgeOnUse) {
                cards.findAndUpgradeSpecialData(c.uniqueId, up ? 8 : 5);
            }
            c.specialData += up ? 8 : 5;

            break;
        }

        case CardId::REAPER: {
            const auto baseDamage = (up ? 5 : 4) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::ReaperAction(baseDamage) );
            break;
        }

        case CardId::RECKLESS_CHARGE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            addToBot( Actions::MakeTempCardInDrawPile({CardId::DAZED}, 1, true) );
            break;

        case CardId::RITUAL_DAGGER:
            addToBot( Actions::RitualDaggerAction(t, calculateCardDamage(c, t, c.specialData)) );
            break;

        case CardId::SEARING_BLOW: {
            const int n = c.getUpgradeCount();
            const int baseDmg = n * (n+7) / 2 + 12;
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, baseDmg)) );
            break;
        }

        case CardId::SEVER_SOUL: // another example of damage being calculated after an action, maybe need a new action to calculate damage later...
            addToBot( Actions::SeverSoulExhaustAction() );
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 22 : 16)) );
            break;

        case CardId::SWIFT_STRIKE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            break;

        case CardId::SWORD_BOOMERANG:
            for (int i = 0; i < (up ? 4 : 3); ++i) {
                addToBot(Actions::SwordBoomerangAction(3+player.getStatus<PS::VIGOR>())); // vigor is removed afterwards so this is a necessary (maybe not 100% accurate) hack
            }
            break;

        case CardId::THUNDERCLAP: {
            int baseDamage = (up ? 7 : 4) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::AttackAllEnemy(baseDamage));
            addToBot( Actions::DebuffAllEnemy<MS::VULNERABLE>(1, false) );
            break;
        }

        case CardId::TWIN_STRIKE: { // todo test with breaking block on first hit and drill relic
            const int dmg = calculateCardDamage(c, t, up ? 7 : 5);
            addToBot(Actions::AttackEnemy(t, dmg));
            addToBot(Actions::AttackEnemy(t, dmg));
            break;
        }

        case CardId::UPPERCUT:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, 13)) );
            addToBot( Actions::DebuffEnemy<MS::WEAK>(t, up ? 2 : 1, false) );
            addToBot( Actions::DebuffEnemy<MS::VULNERABLE>(t, up ? 2 : 1, false) );
            break;

        case CardId::WHIRLWIND: {
            if (!item.ignoreEnergyTotal && player.energy < item.energyOnUse) {
                item.energyOnUse = player.energy;
            }
            const auto baseDamage = (up ? 8 : 5) + player.getStatus<PS::VIGOR>();
            addToBot( Actions::WhirlwindAction(
                baseDamage,
                item.energyOnUse,
                !item.ignoreEnergyTotal && !(item.freeToPlay || c.freeToPlayOnce)
            ));
            break;
        }

        case CardId::WILD_STRIKE:
            addToBot(Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 17 : 12)));
            addToBot( Actions::MakeTempCardInDrawPile( CardInstance(CardId::WOUND), 1, true) );
            break;

        // ************************* Defect *************************

        case CardId::BALL_LIGHTNING:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            addToBot( Actions::ChannelOrb(Orb::LIGHTNING) );
            break;

        case CardId::COLD_SNAP:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 9 : 6)) );
            addToBot( Actions::ChannelOrb(Orb::FROST) );
            break;

        case CardId::BEAM_CELL:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 4 : 3)) );
            addToBot( Actions::DebuffEnemy<MS::VULNERABLE>(t, up ? 2 : 1, false) );
            break;

        case CardId::BARRAGE: {
            // one attack per channeled orb, each resolving independently
            const int orbCount = player.getOrbCount();
            const int dmg = up ? 6 : 4;
            for (int i = 0; i < orbCount; ++i) {
                addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, dmg)) );
            }
            break;
        }

        case CardId::STREAMLINE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 20 : 15)) );
            if (headlessRngKnown) {
                // ReduceCostAction runs after Java's onUseCard hooks, and
                // visits cardInUse and the piles (including an in-limbo copy).
                const auto id=c.uniqueId;
                addToBot({[id](BattleContext &b){
                    if(b.curCardQueueItem.card.uniqueId==id)b.curCardQueueItem.card.modifyCostForCombat(-1);
                    if(!b.cardQueue.isEmpty() && !b.cardQueue.front().copyOutsideLimbo && b.cardQueue.front().card.uniqueId==id)
                        b.cardQueue.front().card.modifyCostForCombat(-1);
                    for(auto *pile:{&b.cards.drawPile,&b.cards.discardPile,&b.cards.exhaustPile})
                        for(auto &card:*pile)if(card.uniqueId==id)card.modifyCostForCombat(-1);
                    for(int i=0;i<b.cards.cardsInHand;++i)
                        if(b.cards.hand[i].uniqueId==id)b.cards.hand[i].modifyCostForCombat(-1);
                }});
            } else c.updateCost(-1);
            break;

        case CardId::COMPILE_DRIVER: {
            int uniqueOrbCount = 0;
            {
                std::bitset<8> seen;
                for (int i = 0; i < player.getOrbCount(); ++i) {
                    seen.set(static_cast<int>(player.orbTypes[i]));
                }
                for (int i = 1; i < 8; ++i) {
                    if (seen.test(i)) {
                        ++uniqueOrbCount;
                    }
                }
            }
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            if (uniqueOrbCount > 0) {
                addToBot( Actions::DrawCards(uniqueOrbCount) );
            }
            break;
        }

        case CardId::CLAW: {
            // GashAction changes the played Claw and every Claw currently in
            // hand/draw/discard. It is not a combat-wide bonus for future cards.
            const int damage = calculateCardDamage(c, t, (up ? 5 : 3) + c.specialData);
            addToBot( Actions::AttackEnemy(t, damage) );

            if(headlessRngKnown) {
                // GashAction modifies cardInUse and the three physical piles,
                // but not the copy waiting in Java's card queue/limbo.
                addToBot({[](BattleContext &b) {
                    b.curCardQueueItem.card.specialData+=2;
                    for(int i=0;i<b.cards.cardsInHand;++i)
                        if(b.cards.hand[i].id==CardId::CLAW)b.cards.hand[i].specialData+=2;
                    for(auto *pile:{&b.cards.drawPile,&b.cards.discardPile})
                        for(auto &other:*pile)if(other.id==CardId::CLAW)other.specialData+=2;
                }});
                break;
            }
            c.specialData += 2;
            for (int i = 0; i < cards.cardsInHand; ++i) {
                auto &other = cards.hand[i];
                if (other.getId() == CardId::CLAW && other.uniqueId != c.uniqueId) {
                    other.specialData += 2;
                }
            }
            for (auto &other : cards.drawPile) {
                if (other.getId() == CardId::CLAW) {
                    other.specialData += 2;
                }
            }
            for (auto &other : cards.discardPile) {
                if (other.getId() == CardId::CLAW) {
                    other.specialData += 2;
                }
            }
            break;
        }

        case CardId::SWEEPING_BEAM:
            addToBot( Actions::AttackAllEnemy(up ? 9 : 6) );
            addToBot( Actions::DrawCards(1) );
            break;

        case CardId::GO_FOR_THE_EYES:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 4 : 3)) );
            addToBot( {[=] (BattleContext &bc) {
                // ForTheEyesAction tests intent base damage. Wither is an
                // ATTACK_DEBUFF with damage, missing from the legacy attack table.
                if (t >= 0 && t < bc.monsters.monsterCount &&
                    (bc.monsters.arr[t].isAttacking() || (bc.headlessRngKnown &&
                        bc.monsters.arr[t].lastMove(MMID::WRITHING_MASS_WITHER)))) {
                    bc.addToTop(Actions::DebuffEnemy<MS::WEAK>(t, up ? 2 : 1, false));
                }
            }});
            break;

        case CardId::BULLSEYE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 11 : 8)) );
            addToBot( Actions::DebuffEnemy<MS::LOCK_ON>(t, up ? 3 : 2, false) );
            break;

        case CardId::MELTER:
            // remove all block first, then deal damage
            addToBot( {[=] (BattleContext &bc) {
                if (t >= 0 && t < bc.monsters.monsterCount) {
                    bc.monsters.arr[t].block = 0;
                }
            }});
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 14 : 10)) );
            break;

        case CardId::SUNDER: {
            const int dmg = calculateCardDamage(c, t, up ? 32 : 24);
            addToBot( Actions::AttackEnemy(t, dmg) );
            addToBot( Actions::SunderAction(t, 3) );
            break;
        }

        case CardId::HYPERBEAM:
            addToBot( Actions::AttackAllEnemy(up ? 34 : 26) );
            addToBot( Actions::DebuffPlayer<PS::FOCUS>(-3, false) );
            break;

        case CardId::THUNDER_STRIKE: {
            const int base = up ? 9 : 7;
            for (int i = 0; i < player.lightningChanneled; ++i) {
                addToBot( Actions::RandomTargetAttack(base, c) );
            }
            break;
        }

        case CardId::METEOR_STRIKE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 30 : 24)) );
            addToBot( Actions::ChannelOrb(Orb::PLASMA, 3) );
            break;

        case CardId::RIP_AND_TEAR:
            addToBot( Actions::RandomTargetAttack(up ? 9 : 7, c) );
            addToBot( Actions::RandomTargetAttack(up ? 9 : 7, c) );
            break;

        case CardId::FTL:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 6 : 5)) );
            if (player.cardsPlayedThisTurn - 1 < (up ? 4 : 3)) {
                addToBot( Actions::DrawCards(1) );
            }
            break;

        case CardId::DOOM_AND_GLOOM:
            addToBot( Actions::AttackAllEnemy(up ? 14 : 10) );
            addToBot( Actions::ChannelOrb(Orb::DARK) );
            break;

        case CardId::ALL_FOR_ONE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 14 : 10)) );
            addToBot( Actions::AllForOneAction() );
            break;

        case CardId::REBOUND:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 12 : 9)) );
            addToBot( Actions::BuffPlayer<PS::REBOUND>(1) );
            break;

        case CardId::CORE_SURGE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 15 : 11)) );
            addToBot( Actions::BuffPlayer<PS::ARTIFACT>(1) );
            break;

        case CardId::BLIZZARD:
            addToBot( Actions::AttackAllEnemy((up ? 3 : 2) * player.frostChanneled) );
            break;

        case CardId::SCRAPE:
            addToBot( Actions::AttackEnemy(t, calculateCardDamage(c, t, up ? 10 : 7)) );
            addToBot( Actions::ScrapeAction(up ? 5 : 4) );
            break;


        default:
            if(!useCharacterCard(*this))throw std::runtime_error(std::string("unimplemented_card:")+getCardStringId(c.id));
            break;
    }
}

// todo a lot of things can be done immediately
void BattleContext::useSkillCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;
    const auto t = item.target;
    const bool up = c.isUpgraded();

    switch (c.getId()) {
        case CardId::DEFEND_RED:
        case CardId::DEFEND_BLUE:
        case CardId::DEFEND_GREEN:
        case CardId::DEFEND_PURPLE:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 8 : 5)) );
            break;

        case CardId::ARMAMENTS:
            addToBot(Actions::GainBlock(calculateCardBlock(5)) );
            if (up) {
                addToBot(Actions::UpgradeAllCardsInHand());
            } else {
                addToBot(Actions::ArmamentsAction());
            }
            break;

        case CardId::APOTHEOSIS:
            addToBot( Actions::ApotheosisAction() );
            break;

        case CardId::APPARITION:
            addToBot( Actions::BuffPlayer<PS::INTANGIBLE>(1) );
            break;

        case CardId::BANDAGE_UP:
            addToBot( Actions::HealPlayer(up ? 6 : 4) );
            break;

        case CardId::BATTLE_TRANCE:
            addToBot( Actions::DrawCards(up ? 4 : 3) );
            addToBot( Actions::DebuffPlayer<PS::NO_DRAW>() );
            break;

        case CardId::BLIND:
            if (up) {
                addToBot( Actions::DebuffAllEnemy<MS::WEAK>(2, false) );
            } else {
                addToBot( Actions::DebuffEnemy<MS::WEAK>(t, 2, false) );
            }
            break;

        case CardId::BLOODLETTING:
            addToBot( Actions::PlayerLoseHp(3, true) );
            addToBot( Actions::GainEnergy(up ? 3 : 2) );
            break;

        case CardId::BURNING_PACT:
            addToBot( Actions::ChooseExhaustOne() );
            addToBot( Actions::DrawCards(up ? 3 : 2) );
            break;

        case CardId::CHRYSALIS:
            addToBot( Actions::PutRandomCardsInDrawPile(CardType::SKILL, up ? 5 : 3) );
            break;

        case CardId::DARK_SHACKLES:
            {
                const int strengthLoss = up ? 15 : 9;
                const bool blockedByArtifact =
                    monsters.arr[t].hasStatus<MS::ARTIFACT>();
                addToBot(
                    Actions::DebuffEnemy<MS::STRENGTH>(
                        t, -strengthLoss, false
                    )
                );
                if (!blockedByArtifact) {
                    addToBot(
                        Actions::BuffEnemy<MS::SHACKLED>(t, strengthLoss)
                    );
                }
            }
            break;

        case CardId::DEEP_BREATH:
            if (!cards.discardPile.empty()) {
                onShuffle();
                addToBot( Actions::EmptyDeckShuffle() );
                addToBot( Actions::ShuffleDrawPile() );
            }
            addToBot( Actions::DrawCards(up ? 2 : 1) );
            break;

        case CardId::DISARM:
            addToBot( Actions::DebuffEnemy<MS::STRENGTH>(t, up ? -3 : -2, false) );
            break;

        case CardId::DISCOVERY:
            // Untyped Discovery uses the ordered live character pool, not the
            // colorless potion's pool. Legacy snapshots do not bind that RNG.
            if(!headlessRngKnown || !runtimeCombatPools.strict)undefinedBehaviorEvoked=true;
            addToBot(Actions::DiscoveryAction(CardType::INVALID, 1));
            break;

        case CardId::DOUBLE_TAP:
            addToBot(Actions::BuffPlayer<PS::DOUBLE_TAP>(up ? 2 : 1));
            break;

        case CardId::DUAL_WIELD:
            addToBot( Actions::DualWieldAction(up ? 2 : 1) );
            break;

        case CardId::ENLIGHTENMENT:
            addToBot( Actions::EnlightenmentAction(up) );
            break;

        case CardId::ENTRENCH:
            addToBot(Actions::EntrenchAction());
            break;

        case CardId::EXHUME:
            addToBot( Actions::ExhumeAction() );
            break;

        case CardId::FINESSE:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 4 : 2)) );
            addToBot( Actions::DrawCards(1) );
            break;

        case CardId::FORETHOUGHT:
            addToBot( Actions::ForethoughtAction(up) );
            break;

        case CardId::FLAME_BARRIER:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 16 : 12)) );
            addToBot( Actions::BuffPlayer<PS::FLAME_BARRIER>(up ? 6 : 4) );
            break;

        case CardId::FLEX:
            addToBot( Actions::BuffPlayer<PS::STRENGTH>(up ? 4 : 2) );
            addToBot( Actions::DebuffPlayer<PS::LOSE_STRENGTH>(up ? 4 : 2) );
            break;

        case CardId::GHOSTLY_ARMOR:
            addToBot( Actions::GainBlock(calculateCardBlock(up  ?  13 : 10)) );
            break;

        case CardId::GOOD_INSTINCTS:
            addToBot( Actions::GainBlock(calculateCardBlock(up  ?  9 : 6)) );
            break;

        case CardId::HAVOC:
            addToBot( Actions::PlayTopCard(monsters.getRandomMonsterIdx(cardRandomRng, true), true) );
            break;

        case CardId::IMPATIENCE: {
            bool hasAttack = false;
            for (int i = 0; i < cards.cardsInHand; ++i) {
                if (cards.hand[i].getType() == CardType::ATTACK) {
                    hasAttack = true;
                    break;
                }
            }
            if (!hasAttack) {
                addToBot(Actions::DrawCards(up ? 3 : 2));
            }
            break;
        }

        case CardId::IMPERVIOUS:
            addToBot( Actions::GainBlock(calculateCardBlock(up  ?  40 : 30)) );
            break;

        case CardId::INFERNAL_BLADE:
            addToBot( Actions::InfernalBladeAction() );
            break;

        case CardId::INTIMIDATE:
            addToBot( Actions::DebuffAllEnemy<MS::WEAK>(up ? 2 : 1, false) ); // game justs adds one for each enemy in order
            break;

        case CardId::JACK_OF_ALL_TRADES: // the game decides the random cards here and adds maketempcardtobot
            addToBot( Actions::JackOfAllTradesAction(up) );
            break;

        case CardId::JAX:
            addToBot( Actions::PlayerLoseHp(3, true) );
            addToBot( Actions::BuffPlayer<PS::STRENGTH>(up ? 3 : 2) );
            break;

        case CardId::LIMIT_BREAK:
            addToBot( Actions::LimitBreakAction() );
            break;

        case CardId::MADNESS:
            addToBot( Actions::MadnessAction() );
            break;

        case CardId::MASTER_OF_STRATEGY:
            addToBot( Actions::DrawCards(up ? 4 : 3) );
            break;

        case CardId::METAMORPHOSIS:
            addToBot( Actions::PutRandomCardsInDrawPile(CardType::ATTACK, up ? 5 : 3) );
            break;

        case CardId::OFFERING:
            addToBot( Actions::PlayerLoseHp(6, true) );
            addToBot( Actions::GainEnergy(2) );
            addToBot( Actions::DrawCards(up ? 5 : 3) );
            break;

        case CardId::PANACEA:
            addToBot( Actions::BuffPlayer<PS::ARTIFACT>(up ? 2 : 1) );
            break;

        case CardId::PANIC_BUTTON:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 40 : 30)) );
            addToBot( Actions::DebuffPlayer<PS::NO_BLOCK>(2) );
            break;

        case CardId::POWER_THROUGH:
            addToBot( Actions::MakeTempCardInHand(CardId::WOUND, false, 2) );
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 20 : 15)) );
            break;

        case CardId::PURITY:
            addToBot( Actions::ExhaustMany(up ? 5 : 3) );
            break;

        case CardId::RAGE:
            addToBot( Actions::BuffPlayer<PS::RAGE>(up ? 5 : 3) );
            break;

        case CardId::SECRET_TECHNIQUE:
            addToBot( Actions::DrawToHandAction(CardSelectTask::SECRET_TECHNIQUE, CardType::SKILL) );
            break;

        case CardId::SECRET_WEAPON:
            addToBot( Actions::DrawToHandAction(CardSelectTask::SECRET_WEAPON, CardType::ATTACK) );
            break;

        case CardId::SECOND_WIND:
            addToBot( Actions::SecondWindAction(calculateCardBlock(up ? 7 : 5)) );
            break;

        case CardId::SEEING_RED:
            addToBot( Actions::GainEnergy(2) );
            break;

        case CardId::SENTINEL:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 8 : 5)) );
            break;

        case CardId::SHOCKWAVE:
            addToBot( Actions::DebuffAllEnemy<MS::WEAK>(up ? 5 : 3, false) );
            addToBot( Actions::DebuffAllEnemy<MS::VULNERABLE>(up ? 5 : 3, false) );
            break;

        case CardId::SHRUG_IT_OFF:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 11 : 8)) );
            addToBot( Actions::DrawCards(1) );
            break;

        case CardId::SPOT_WEAKNESS:
            addToBot( Actions::SpotWeaknessAction(t, up ? 4 : 3) );
            break;

        case CardId::THE_BOMB:
            addToBot( Actions::BuffPlayer<PS::THE_BOMB>(up ? 50 : 40) );
            break;

        case CardId::THINKING_AHEAD: // same as upgraded warcry
            addToBot( Actions::DrawCards(2) );
            addToBot( Actions::WarcryAction() );
            break;

        case CardId::TRANSMUTATION:
            if (player.energy > item.energyOnUse) {
                item.energyOnUse = player.energy;
            }
            if (!item.ignoreEnergyTotal && player.energy < item.energyOnUse) {
                item.energyOnUse = player.energy;
            }

            addToBot( Actions::TransmutationAction(
                up,
                item.energyOnUse,
                !item.ignoreEnergyTotal && !(item.freeToPlay || c.freeToPlayOnce)
            ));
            break;

        case CardId::TRIP: // maybe fixed --- todo this doesn't work properly because it only requires a target when not upgraded, also the trip card doesn't uses its own implementation of debuff all enemy
            if (up) {
                addToBot( Actions::DebuffAllEnemy<MS::VULNERABLE>(2, false) );
            } else {
                addToBot( Actions::DebuffEnemy<MS::VULNERABLE>(t, 2, false) );
            }
            break;

        case CardId::TRUE_GRIT:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 9 : 7)) );
            if (up) {
                addToBot( Actions::ChooseExhaustOne() );
            } else {
                addToBot( Actions::ExhaustRandomCardInHand(1) );
            }
            break;

        case CardId::VIOLENCE:
            addToBot( Actions::ViolenceAction(up ? 4 : 3) );
            break;

        case CardId::WARCRY:
            addToBot( Actions::DrawCards(up ? 2 : 1) );
            addToBot( Actions::WarcryAction() );
            break;

        // ************************* Defect *************************

        case CardId::ZAP:
            addToBot( Actions::ChannelOrb(Orb::LIGHTNING) );
            break;

        case CardId::DUALCAST:
            addToBot( Actions::EvokeNextOrb(2) );
            break;

        case CardId::DARKNESS:
            addToBot( Actions::ChannelOrb(Orb::DARK) );
            if (up) {
                addToBot( {[=] (BattleContext &bc) {
                    for (int i = 0; i < bc.player.getOrbCount(); ++i) {
                        if (bc.player.orbTypes[i] == Orb::DARK) {
                            bc.player.triggerOrbPassive(bc, i);
                        }
                    }
                }});
            }
            break;

        case CardId::RECURSION:
            addToBot( Actions::RecursionAction() );
            break;

        case CardId::RAINBOW:
            addToBot( Actions::ChannelOrb(Orb::LIGHTNING) );
            addToBot( Actions::ChannelOrb(Orb::FROST) );
            addToBot( Actions::ChannelOrb(Orb::DARK) );
            break;

        case CardId::COOLHEADED:
            addToBot( Actions::ChannelOrb(Orb::FROST) );
            addToBot( Actions::DrawCards(up ? 2 : 1) );
            break;

        case CardId::CHARGE_BATTERY:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 10 : 7)) );
            addToBot( Actions::BuffPlayer<PS::ENERGIZED>(1) );
            break;

        case CardId::LEAP:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 12 : 9)) );
            break;

        case CardId::STEAM_BARRIER: {
            const int reduction = c.specialData;
            c.specialData = static_cast<std::int16_t>(reduction + 1);
            const int base=(up ? 8 : 6)-reduction;
            addToBot(Actions::GainBlock(calculateCardBlock(headlessRngKnown?base:std::max(0,base))));
            if (headlessRngKnown && item.purgeOnUse) {
                // ModifyBlockAction follows the original instance's UUID.
                const auto id=c.uniqueId;
                addToBot({[id](BattleContext &b) {
                    for (auto *pile:{&b.cards.drawPile,&b.cards.discardPile,&b.cards.exhaustPile})
                        for (auto &card:*pile) if (card.uniqueId==id) ++card.specialData;
                    for (int i=0;i<b.cards.cardsInHand;++i)
                        if (b.cards.hand[i].uniqueId==id) ++b.cards.hand[i].specialData;
                }});
            }
            break;
        }

        case CardId::STACK:
            addToBot( Actions::GainBlock(calculateCardBlock(static_cast<int>(cards.discardPile.size()) + (up ? 3 : 0))) );
            break;

        case CardId::BOOT_SEQUENCE:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 13 : 10)) );
            break;

        case CardId::HOLOGRAM:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 5 : 3)) );
            addToBot( Actions::BetterDiscardPileToHandAction(1, CardSelectTask::HOLOGRAM) );
            break;

        case CardId::TURBO:
            addToBot( Actions::GainEnergy(up ? 3 : 2) );
            addToBot( Actions::MakeTempCardInDiscard(CardInstance(CardId::VOID)) );
            break;

        case CardId::SKIM:
            addToBot( Actions::DrawCards(up ? 4 : 3) );
            break;

        case CardId::RECYCLE:
            addToBot( Actions::RecycleCardSelectAction() );
            break;

        case CardId::REPROGRAM:
            addToBot( Actions::DebuffPlayer<PS::FOCUS>(-(up ? 2 : 1), false) );
            addToBot( Actions::BuffPlayer<PS::STRENGTH>(up ? 2 : 1) );
            addToBot( Actions::BuffPlayer<PS::DEXTERITY>(up ? 2 : 1) );
            break;

        case CardId::AUTO_SHIELDS:
            if (player.block == 0) {
                addToBot( Actions::GainBlock(calculateCardBlock(up ? 15 : 11)) );
            }
            break;

        case CardId::REINFORCED_BODY: {
            if (!item.ignoreEnergyTotal && player.energy < item.energyOnUse) {
                item.energyOnUse = player.energy;
            }
            const bool useEnergy = !item.ignoreEnergyTotal
                && !(item.freeToPlay || c.freeToPlayOnce);
            const int effectCount = item.energyOnUse
                + (player.hasRelic<R::CHEMICAL_X>() ? 2 : 0);
            if (useEnergy) {
                addToBot({[] (BattleContext &bc) {
                    bc.player.useEnergy(bc.player.energy);
                }});
            }
            const auto block = up ? 9 : 7;
            for (int i = 0; i < effectCount; ++i) {
                addToBot( Actions::GainBlock(calculateCardBlock(block)) );
            }
            break;
        }

        case CardId::DOUBLE_ENERGY:
            // Resolve after the card's normal energy cost has been paid.
            addToBot({[] (BattleContext &bc) {
                bc.player.gainEnergy(bc.player.energy);
            }});
            break;

        case CardId::FORCE_FIELD:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 16 : 12)) );
            break;

        case CardId::EQUILIBRIUM:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 16 : 13)) );
            addToBot( Actions::BuffPlayer<PS::EQUILIBRIUM>(1) );
            break;

        case CardId::CHAOS:
            if (headlessRngKnown) {
                // Roll all ChannelActions during use(), before evoking any Lightning.
                constexpr Orb orbs[] = {Orb::DARK, Orb::FROST, Orb::LIGHTNING, Orb::PLASMA};
                for (int i = 0; i < (up ? 2 : 1); ++i)
                    addToBot(Actions::ChannelOrb(orbs[cardRandomRng.random(3)]));
            } else addToBot(Actions::ChaosAction(up ? 2 : 1));
            break;

        case CardId::CONSUME:
            addToBot( Actions::BuffPlayer<PS::FOCUS>(up ? 3 : 2) );
            addToBot( {[=] (BattleContext &bc) {
                bc.player.orbSlots = static_cast<std::int8_t>(
                    std::max(0, static_cast<int>(bc.player.orbSlots) - 1)
                );
                // losing an orb slot removes the rightmost orb
                while (bc.player.getOrbCount() > bc.player.orbSlots) {
                    bc.player.removeOrb(bc.player.getOrbCount() - 1);
                }
            }});
            break;

        case CardId::GENETIC_ALGORITHM: {
            // GainBlockAction captures the current card block before IncreaseMiscAction
            // increments the live instances and the matching master-deck instance.
            const int block=calculateCardBlock(c.specialData);
            addToBot({[id=c.uniqueId,increment=up?3:2](BattleContext &b) {
                auto increase=[&](CardInstance &x) {
                    if(x.id==CardId::GENETIC_ALGORITHM && x.uniqueId==id)x.specialData+=increment;
                };
                increase(b.curCardQueueItem.card);
                for(int i=0;i<b.cards.cardsInHand;++i)increase(b.cards.hand[i]);
                for(auto *pile:{&b.cards.drawPile,&b.cards.discardPile,&b.cards.exhaustPile})
                    for(auto &x:*pile)increase(x);
                if(b.headlessRngKnown && b.masterDeckKnown)for(auto &x:b.masterDeck)increase(x);
            }});
            addToBot(Actions::GainBlock(block));
            break;
        }

        case CardId::WHITE_NOISE:
            addToBot( Actions::WhiteNoiseAction(1) );
            break;

        case CardId::SEEK:
            addToBot( Actions::SeekAction(up ? 2 : 1) );
            break;

        case CardId::FUSION:
            addToBot( Actions::ChannelOrb(Orb::PLASMA) );
            break;

        case CardId::AGGREGATE:
            addToBot( {[=] (BattleContext &bc) {
                const int energy = static_cast<int>(bc.cards.drawPile.size()) / (up ? 3 : 4);
                if (energy > 0) {
                    bc.player.gainEnergy(energy);
                }
            }});
            break;

        case CardId::REBOOT:
            addToBot( Actions::RebootAction(up ? 6 : 4) );
            break;

        case CardId::CHILL:
            // Chill queues channels before UseCardAction hooks (including Hex).
            for (int i = 0; i < monsters.monsterCount; ++i) {
                if (!monsters.arr[i].isDeadOrEscaped()) addToBot(Actions::ChannelOrb(Orb::FROST));
            }
            break;

        case CardId::FISSION:
            addToBot( Actions::FissionAction(1, up) );
            break;

        case CardId::TEMPEST: {
            if (!item.ignoreEnergyTotal && player.energy < item.energyOnUse) {
                item.energyOnUse = player.energy;
            }
            const bool useEnergy = !item.ignoreEnergyTotal
                && !(item.freeToPlay || c.freeToPlayOnce);
            const int count = item.energyOnUse
                + (player.hasRelic<R::CHEMICAL_X>() ? 2 : 0)
                + (up ? 1 : 0);
            if (headlessRngKnown) {
                // TempestAction appends channels when it executes. Earlier
                // on-use hooks such as Hex stay ahead of those channels.
                addToBot({[count,useEnergy](BattleContext &bc) {
                    if (count <= 0) return;
                    bc.addToBot(Actions::ChannelOrb(Orb::LIGHTNING, count));
                    if (useEnergy) bc.player.useEnergy(bc.player.energy);
                }});
                break;
            }
            if (useEnergy) {
                addToBot({[] (BattleContext &bc) {
                    bc.player.useEnergy(bc.player.energy);
                }});
            }
            addToBot( Actions::ChannelOrb(Orb::LIGHTNING, count) );
            break;
        }

        case CardId::MULTI_CAST: {
            if (!item.ignoreEnergyTotal && player.energy < item.energyOnUse) {
                item.energyOnUse = player.energy;
            }
            const bool useEnergy = !item.ignoreEnergyTotal
                && !(item.freeToPlay || c.freeToPlayOnce);
            const int count = item.energyOnUse
                + (player.hasRelic<R::CHEMICAL_X>() ? 2 : 0)
                + (up ? 1 : 0);
            if (useEnergy) {
                addToBot({[] (BattleContext &bc) {
                    bc.player.useEnergy(bc.player.energy);
                }});
            }
            if(!headlessRngKnown || count>0)addToBot(Actions::EvokeNextOrb(count));
            break;
        }

        case CardId::GLACIER:
            addToBot( Actions::GainBlock(calculateCardBlock(up ? 10 : 7)) );
            addToBot( Actions::ChannelOrb(Orb::FROST, 2) );
            break;

        case CardId::OVERCLOCK:
            addToBot( Actions::DrawCards(up ? 3 : 2) );
            addToBot( Actions::MakeTempCardInDiscard(CardInstance(CardId::BURN)) );
            break;

        case CardId::AMPLIFY:
            addToBot( Actions::BuffPlayer<PS::AMPLIFY>(up ? 2 : 1) );
            break;

        default:
            if(!useCharacterCard(*this))throw std::runtime_error(std::string("unimplemented_card:")+getCardStringId(c.id));
            break;
    }
}

void BattleContext::usePowerCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    const bool up = c.isUpgraded();

    switch (c.getId()) {

        case CardId::BARRICADE:
            player.setHasStatus<PS::BARRICADE>(true);
            break;

        case CardId::BERSERK:
            if (headlessRngKnown) addToBot(Actions::BuffPlayer<PS::BERSERK>(1));
            else ++player.energyPerTurn;
            addToBot( Actions::DebuffPlayer<PS::VULNERABLE>(up ? 1 : 2, false) );
            break;

        case CardId::BRUTALITY:
            addToBot( Actions::BuffPlayer<PS::BRUTALITY>(1) );
            break;

        case CardId::CORRUPTION:
            if (!headlessRngKnown || !player.hasStatus<PS::CORRUPTION>()) {
                if (headlessRngKnown) {
                    // ApplyPowerAction changes the costs when constructed,
                    // before Mummified Hand chooses a nonzero-cost card.
                    auto discount=[](CardInstance &card) {
                        if (card.getType()==CardType::SKILL) card.modifyCostForCombat(-9);
                    };
                    for (int i=0;i<cards.cardsInHand;++i) discount(cards.hand[i]);
                    for (auto *pile:{&cards.drawPile,&cards.discardPile,&cards.exhaustPile})
                        for (auto &card:*pile) discount(card);
                }
                addToBot( Actions::BuffPlayer<PS::CORRUPTION>() );
            }
            break;

        case CardId::COMBUST:
            addToBot( Actions::BuffPlayer<PS::COMBUST>(up ? 7 : 5) );
            break;

        case CardId::DEMON_FORM:
            addToBot( Actions::BuffPlayer<PS::DEMON_FORM>(up ? 3 : 2) );
            break;

        case CardId::DARK_EMBRACE:
            addToBot( Actions::BuffPlayer<PS::DARK_EMBRACE>(1) );
            break;

        case CardId::EVOLVE:
            addToBot( Actions::BuffPlayer<PS::EVOLVE>(up ? 2 : 1) );
            break;

        case CardId::FEEL_NO_PAIN:
            addToBot( Actions::BuffPlayer<PS::FEEL_NO_PAIN>(up ? 4 : 3) );
            break;

        case CardId::FIRE_BREATHING:
            addToBot( Actions::BuffPlayer<PS::FIRE_BREATHING>(up ? 10 : 6) );
            break;

        case CardId::INFLAME:
            addToBot( Actions::BuffPlayer<PS::STRENGTH>(up ? 3 : 2) );
            break;

        case CardId::JUGGERNAUT:
            addToBot( Actions::BuffPlayer<PS::JUGGERNAUT>(up ? 7 : 5) );
            break;

        case CardId::MAGNETISM:
            addToBot( Actions::BuffPlayer<PS::MAGNETISM>(1) );
            break;

        case CardId::MAYHEM:
            addToBot( Actions::BuffPlayer<PS::MAYHEM>(1) );
            break;

        case CardId::METALLICIZE:
            addToBot( Actions::BuffPlayer<PS::METALLICIZE>(up ? 4 : 3) );
            break;

        case CardId::PANACHE:
            addToBot( Actions::BuffPlayer<PS::PANACHE>(up ? 14 : 10) );
            break;

        case CardId::RUPTURE:
            addToBot(Actions::BuffPlayer<PS::RUPTURE>(up ? 2 : 1));
            break;

        case CardId::SADISTIC_NATURE:
            addToBot( Actions::BuffPlayer<PS::SADISTIC>(up ? 7 : 5) );
            break;

        case CardId::WRAITH_FORM:
            addToBot( Actions::BuffPlayer<PS::INTANGIBLE>(up ? 3 : 2) );
            addToBot( Actions::DebuffPlayer<PS::WRAITH_FORM>(-1, false) );
            break;

        // ************************* Defect *************************

        case CardId::STORM:
            addToBot( Actions::BuffPlayer<PS::STORM>(1) );
            break;

        case CardId::LOOP:
            addToBot( Actions::BuffPlayer<PS::LOOP>(up ? 2 : 1) );
            break;

        case CardId::HEATSINKS:
            addToBot( Actions::BuffPlayer<PS::HEATSINKS>(up ? 2 : 1) );
            break;

        case CardId::STATIC_DISCHARGE:
            addToBot( Actions::BuffPlayer<PS::STATIC_DISCHARGE>(up ? 2 : 1) );
            break;

        case CardId::SELF_REPAIR:
            addToBot( Actions::BuffPlayer<PS::SELF_REPAIR>(up ? 10 : 7) );
            break;

        case CardId::HELLO_WORLD:
            addToBot( Actions::BuffPlayer<PS::HELLO_WORLD>(1) );
            break;

        case CardId::MACHINE_LEARNING:
            if(headlessRngKnown)++player.cardDrawPerTurn; // DrawPower constructor changes the normal draw.
            addToBot( Actions::BuffPlayer<PS::MACHINE_LEARNING>(1) );
            break;

        case CardId::BIASED_COGNITION:
            addToBot( Actions::BuffPlayer<PS::FOCUS>(up ? 5 : 4) );
            addToBot( Actions::DebuffPlayer<PS::BIAS>(1, false) );
            break;

        case CardId::BUFFER:
            addToBot( Actions::BuffPlayer<PS::BUFFER>(up ? 2 : 1) );
            break;

        case CardId::ECHO_FORM:
            addToBot( Actions::BuffPlayer<PS::ECHO_FORM>(1) );
            break;

        case CardId::CREATIVE_AI:
            addToBot( Actions::BuffPlayer<PS::CREATIVE_AI>(1) );
            break;

        case CardId::ELECTRODYNAMICS:
            addToBot( Actions::BuffPlayer<PS::ELECTRO>(1) );
            addToBot( Actions::ChannelOrb(Orb::LIGHTNING, up ? 3 : 2) );
            break;

        case CardId::DEFRAGMENT:
            addToBot( Actions::BuffPlayer<PS::FOCUS>(up ? 2 : 1) );
            break;

        case CardId::CAPACITOR:
            addToBot( Actions::IncreaseOrbSlots(up ? 3 : 2) );
            break;

        default:
            if(!useCharacterCard(*this))throw std::runtime_error(std::string("unimplemented_card:")+getCardStringId(c.id));
            break;
    }

}


void BattleContext::onUseAttackCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    auto &p = player;
    ++p.attacksPlayedThisTurn;

    // ********* Powers onUseCard *********

    if (p.hasStatus<PS::AFTER_IMAGE>()) {
        addToBot(Actions::GainBlock(p.getStatus<PS::AFTER_IMAGE>()));
    }

    if (!item.purgeOnUse && p.hasStatus<PS::DOUBLE_TAP>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::DOUBLE_TAP>();
    }

    if (!item.purgeOnUse && p.hasStatus<PS::DUPLICATION>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::DUPLICATION>();
    }

    const auto echoForm = p.getStatus<PS::ECHO_FORM>();
    if (!item.purgeOnUse && echoForm) {
        const bool echoFormActive =
            player.cardsPlayedThisTurn - player.echoFormCardsDoubled <= echoForm;
        if (echoFormActive) {
            ++player.echoFormCardsDoubled;
            queuePurgeCard(c, item.target);
        }
    }

    if (p.hasStatus<PS::PANACHE>() && --p.panacheCounter <= 0) {
        p.panacheCounter = 5;
        addToBot( Actions::DamageAllEnemy(p.getStatus<PS::PANACHE>()) );
    }

    if (p.hasStatus<PS::RAGE>()) {
        addToBot( Actions::GainBlock(p.getStatus<PS::RAGE>()) );
    }

    if (p.hasStatus<PS::VIGOR>()) {
        p.removeStatus<PS::VIGOR>();
    }

    if (p.hasStatus<PS::FREE_ATTACK_POWER>()) {
        p.decrementStatus<PS::FREE_ATTACK_POWER>();
    }

    if (p.hasStatus<PS::PEN_NIB>()) {
        // todo does this need to be added to bot?
        addToBot( Actions::RemoveStatus<PS::PEN_NIB>() );
    }

    // ********* Relics onUseCard *********
    // todo order of relics

    if (p.hasRelic<R::INK_BOTTLE>()) {
        p.inkBottleCounter++;
        if (p.inkBottleCounter == 10) {
            p.inkBottleCounter = 0;
            addToBot( Actions::DrawCards(1) );
        }
    }

    if (p.hasRelic<R::KUNAI>() && p.attacksPlayedThisTurn % 3 == 0) {
        addToBot( Actions::BuffPlayer<PS::DEXTERITY>(1) );
    }

    if (p.hasRelic<R::ORANGE_PELLETS>()) {
        p.orangePelletsCardTypesPlayed.set(static_cast<int>(CardType::ATTACK), true); // set bit 0 true
        if (p.orangePelletsCardTypesPlayed.all()) {
            p.orangePelletsCardTypesPlayed.reset();
            addToBot(Actions::RemovePlayerDebuffs());
        }
    }

    if (p.hasRelic<R::ORNAMENTAL_FAN>() && p.attacksPlayedThisTurn % 3 == 0) {
        addToBot( Actions::GainBlock(4) );
    }

    if (p.hasRelic<R::SHURIKEN>() && p.attacksPlayedThisTurn % 3 == 0) {
        addToBot( Actions::BuffPlayer<PS::STRENGTH>(1) );
    }

    if (headlessRngKnown && p.hasRelic<R::ART_OF_WAR>()) p.artOfWarGainEnergyNext=false;

    const bool necroCost=(c.costForTurn>=2 && (!headlessRngKnown || !c.freeToPlayOnce))
        || (c.isXCost() && item.energyOnUse>=2);
    if (p.hasRelic<R::NECRONOMICON>() && !p.haveUsedNecronomiconThisTurn
        && (headlessRngKnown || !item.freeToPlay) && !item.purgeOnUse && necroCost) {
        queuePurgeCard(c, item.target,headlessRngKnown);
        p.haveUsedNecronomiconThisTurn = true;
    }

    if (p.hasRelic<R::PEN_NIB>()) {
        ++p.penNibCounter;
        if (p.penNibCounter == 9) {
            addToBot( Actions::BuffPlayer<PS::PEN_NIB>(1) );
            p.penNibCounter = -1; // take note of this
        }
    }

    if (p.hasRelic<R::DUALITY>()) {
        addToBot(Actions::DualityAction());
    }

    if (p.hasRelic<R::NUNCHAKU>()) {
        if (++p.nunchakuCounter >= 10) {
            addToBot(Actions::GainEnergy(1));
            p.nunchakuCounter = 0;
        }
    }

    /*
     *  for each card in hand : TriggerOnCardPlayed
     *  for each card in discardPile : TriggerOnCardPlayed
     *  for each card in drawPile : TriggerOnCardPlayed
     */

    // ********* Enemy Powers onUseCard *********

    // todo Choke Power

    auto &m = monsters.arr[0];
    if (m.hasStatus<MS::SHARP_HIDE>()) {
        addToBot( Actions::DamagePlayer(m.getStatus<MS::SHARP_HIDE>()));
    }

}

void BattleContext::onUseSkillCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    auto &p = player;
    ++p.skillsPlayedThisTurn;

    // ********* Powers onUseCard *********

    if (p.hasStatus<PS::AFTER_IMAGE>()) {
        addToBot(Actions::GainBlock(p.getStatus<PS::AFTER_IMAGE>()));
    }

    if (!item.purgeOnUse && p.hasStatus<PS::BURST>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::BURST>();
    }

    if (!item.purgeOnUse && p.hasStatus<PS::DUPLICATION>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::DUPLICATION>();
    }

    const auto echoForm = p.getStatus<PS::ECHO_FORM>();
    if (!item.purgeOnUse && echoForm) {
        const bool echoFormActive =
            player.cardsPlayedThisTurn - player.echoFormCardsDoubled <= echoForm;
        if (echoFormActive) {
            ++player.echoFormCardsDoubled;
            queuePurgeCard(c, item.target);
        }
    }

    if (p.hasStatus<PS::HEX>()) {
        addToBot( Actions::MakeTempCardInDrawPile(CardInstance(CardId::DAZED), headlessRngKnown?p.getStatus<PS::HEX>():1, true) );
    }

    if (p.hasStatus<PS::PANACHE>() && --p.panacheCounter <= 0) {
        p.panacheCounter = 5;
        addToBot( Actions::DamageAllEnemy(p.getStatus<PS::PANACHE>()) );
    }

    // todo Storm
    // todo Heatsinks
    // todo BirdFacedUrn

    // ********* Relics onUseCard *********
    const auto skillRelics=headlessRngKnown?headlessSkillRelics:
        std::array<R,3>{R::INK_BOTTLE,R::ORANGE_PELLETS,R::LETTER_OPENER};
    for(const auto relic:skillRelics) {
        if(relic==R::INK_BOTTLE && p.hasRelic<R::INK_BOTTLE>()) {
            if(++p.inkBottleCounter==10) {
                p.inkBottleCounter=0;
                addToBot(Actions::DrawCards(1));
            }
        } else if(relic==R::ORANGE_PELLETS && p.hasRelic<R::ORANGE_PELLETS>()) {
            p.orangePelletsCardTypesPlayed.set(static_cast<int>(CardType::SKILL),true);
            if(p.orangePelletsCardTypesPlayed.all()) {
                p.orangePelletsCardTypesPlayed.reset();
                addToBot(Actions::RemovePlayerDebuffs());
            }
        } else if(relic==R::LETTER_OPENER && p.hasRelic<R::LETTER_OPENER>()
                  && p.skillsPlayedThisTurn>=3 && p.skillsPlayedThisTurn%3==0) {
            addToBot(Actions::DamageAllEnemy(5));
        }
    }

    if (p.hasRelic<R::MUMMIFIED_HAND>()) {
        // todo
    }

    /*
     *  for each card in hand : TriggerOnCardPlayed
     *  for each card in discardPile : TriggerOnCardPlayed
     *  for each card in drawPile : TriggerOnCardPlayed
     */

    // ********* Enemy Powers onUseCard *********
    // todo Choke Power

    auto &m = monsters.arr[0];
    if (m.hasStatus<MS::ENRAGE>()) {
        m.buff<MS::STRENGTH>(m.getStatus<MS::ENRAGE>());
    }
}

void BattleContext::onUsePowerCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;
    auto &p = player;
    ++powersPlayedThisCombat;

    if (p.hasStatus<PS::AFTER_IMAGE>()) {
        addToBot(Actions::GainBlock(p.getStatus<PS::AFTER_IMAGE>()));
    }

    if (!item.purgeOnUse && p.hasStatus<PS::DUPLICATION>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::DUPLICATION>();
    }

    const auto echoForm = p.getStatus<PS::ECHO_FORM>();
    if (!item.purgeOnUse && echoForm) {
        const bool echoFormActive =
            player.cardsPlayedThisTurn - player.echoFormCardsDoubled <= echoForm;
        if (echoFormActive) {
            ++player.echoFormCardsDoubled;
            queuePurgeCard(c, item.target);
        }
    }

    // Java iterates powers in their stable list order. Preserve the only
    // currently order-sensitive pair instead of grouping all generic powers
    // ahead of Defect-specific powers.
    const bool stormBeforeHex = headlessRngKnown && miscBits.test(STORM_BEFORE_HEX)
        && p.hasStatus<PS::STORM>() && p.hasStatus<PS::HEX>();
    if (stormBeforeHex) {
        addToBot(Actions::ChannelOrb(Orb::LIGHTNING, p.getStatus<PS::STORM>()));
    }

    if (p.hasStatus<PS::HEX>()) {
        addToBot( Actions::MakeTempCardInDrawPile(CardInstance(CardId::DAZED), 1, true) );
    }

    if (p.hasStatus<PS::PANACHE>() && --p.panacheCounter <= 0) {
        p.panacheCounter = 5;
        addToBot( Actions::DamageAllEnemy(p.getStatus<PS::PANACHE>()) );
    }

    // ********* Defect powers onUsePowerCard *********

    // Amplify: the next 1(2) Power cards are played twice
    if (!item.purgeOnUse && p.hasStatus<PS::AMPLIFY>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::AMPLIFY>();
    }

    // Storm: channel a Lightning orb whenever a Power card is played
    if (p.hasStatus<PS::STORM>() && !stormBeforeHex) {
        addToBot(Actions::ChannelOrb(Orb::LIGHTNING, p.getStatus<PS::STORM>()));
    }

    // Heatsinks: draw a card whenever a Power card is played
    if (p.hasStatus<PS::HEATSINKS>()) {
        auto draw=Actions::DrawCards(p.getStatus<PS::HEATSINKS>());
        if(headlessRngKnown)addToTop(draw);else addToBot(draw);
    }

    // ********* Relics onUseCard *********

    if (p.hasRelic<R::BIRD_FACED_URN>()) {
        // Pain's later on-play callback queues HP loss ahead of this heal.
        if (headlessRngKnown) addToTop(Actions::HealPlayer(2));
        else p.heal(2);
    }

    if (p.hasRelic<R::INK_BOTTLE>()) {
        p.inkBottleCounter++;
        if (p.inkBottleCounter == 10) {
            p.inkBottleCounter = 0;
            addToBot( Actions::DrawCards(1) );
        }
    }

    if (p.hasRelic<R::ORANGE_PELLETS>()) {
        p.orangePelletsCardTypesPlayed.set(static_cast<int>(CardType::POWER), true); // set bit 0 true
        if (p.orangePelletsCardTypesPlayed.all()) {
            p.orangePelletsCardTypesPlayed.reset();
            addToBot(Actions::RemovePlayerDebuffs());
        }
    }

    if (p.hasRelic<R::MUMMIFIED_HAND>()) {
        mummifiedHandOnUsePower();
    }

    // UseCardAction calls relics before card triggers. Mummified Hand must
    // choose from the hand before Force Field discounts take effect.
    if (c.getId() != CardId::FORCE_FIELD) {
        for (int i = 0; i < cards.cardsInHand; ++i) {
            auto &handCard = cards.hand[i];
            if (handCard.getId() == CardId::FORCE_FIELD) {
                handCard.updateCost(-1);
                ++handCard.specialData;
            }
        }
        for (auto &drawCard : cards.drawPile) {
            if (drawCard.getId() == CardId::FORCE_FIELD) {
                drawCard.updateCost(-1);
                ++drawCard.specialData;
            }
        }
        for (auto &discardCard : cards.discardPile) {
            if (discardCard.getId() == CardId::FORCE_FIELD) {
                discardCard.updateCost(-1);
                ++discardCard.specialData;
            }
        }
    }

    if(headlessRngKnown)for(int i=0;i<monsters.monsterCount;++i) {
        auto &m=monsters.arr[i];
        if(m.id==MonsterId::AWAKENED_ONE && m.isTargetable() && m.hasStatus<MS::CURIOSITY>()) {
            const auto amount=m.getStatus<MS::CURIOSITY>();
            // Panache/Storm may down phase one before ApplyPowerAction runs.
            addToBot({[i,amount](BattleContext &b){
                auto &target=b.monsters.arr[i];
                if(target.isTargetable())target.buff<MS::STRENGTH>(amount);
            }});
        }
    }
}

void BattleContext::onUseStatusOrCurseCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;
    auto &p = player;

    if (p.hasStatus<PS::AFTER_IMAGE>()) {
        addToBot(Actions::GainBlock(p.getStatus<PS::AFTER_IMAGE>()));
    }

    if (!item.purgeOnUse && p.hasStatus<PS::DUPLICATION>()) {
        queuePurgeCard(c, item.target);
        p.decrementStatus<PS::DUPLICATION>();
    }

    const auto echoForm = p.getStatus<PS::ECHO_FORM>();
    if (!item.purgeOnUse && echoForm) {
        const bool echoFormActive =
            player.cardsPlayedThisTurn - player.echoFormCardsDoubled <= echoForm;
        if (echoFormActive) {
            ++player.echoFormCardsDoubled;
            queuePurgeCard(c, item.target);
        }
    }

    if (p.hasStatus<PS::HEX>()) {
        addToBot( Actions::MakeTempCardInDrawPile(CardInstance(CardId::DAZED), 1, true) );
    }

    if (p.hasStatus<PS::PANACHE>() && --p.panacheCounter <= 0) {
        p.panacheCounter = 5;
        addToBot( Actions::DamageAllEnemy(p.getStatus<PS::PANACHE>()) );
    }

    if (c.getType() == CardType::CURSE) {
        if (p.hasRelic<R::BLUE_CANDLE>()) {
            addToBot( Actions::PlayerLoseHp(1, true) );
            item.exhaustOnUse = true;
            if(headlessRngKnown && !c.doesExhaust())c.forcedExhaust=true;
        }

    } else if (c.getType() == CardType::STATUS) {
        if (p.hasRelic<R::MEDICAL_KIT>()) {
            item.exhaustOnUse = true;
            if(headlessRngKnown && !c.doesExhaust())c.forcedExhaust=true;
        }
    }

    if (p.hasRelic<R::INK_BOTTLE>()) {
        p.inkBottleCounter++;
        if (p.inkBottleCounter == 10) {
            p.inkBottleCounter = 0;
            addToBot( Actions::DrawCards(1) );
        }
    }

}

void BattleContext::refreshHeadlessCorruptionHand(int count) {
    if (!headlessRngKnown || !player.hasStatus<PS::CORRUPTION>()) return;
    for (int i=0;i<count;++i) {
        auto &card=cards.hand[i];
        if (card.getType()==CardType::SKILL && card.costForTurn!=0)
            card.modifyCostForCombat(-9);
    }
}

void BattleContext::onAfterUseCard() {
    auto &item = curCardQueueItem;
    auto &c = item.card;

    if (item.triggerOnUse) {
        auto &m = monsters.arr[0];
        if (m.hasStatus<MS::TIME_WARP>()) {
            auto timeWarp = m.getStatus<MS::TIME_WARP>();
            if (timeWarp == 11) {
                m.setStatus<MS::TIME_WARP>(0);
                m.buff<MS::STRENGTH>(2);
                callEndTurnEarlySequence();

            } else {
                m.setStatus<MS::TIME_WARP>(timeWarp + 1);
                ++timeWarp;
            }
        }
        if (m.hasStatus<MS::SLOW>()) {
            m.buff<MS::SLOW>(1);
        }
        if (m.hasStatus<MS::BEAT_OF_DEATH>()) {
            addToBot( Actions::DamagePlayer(m.getStatus<MS::BEAT_OF_DEATH>()) );
        }
    }

    if (item.purgeOnUse) {
        return;
    }

    bool rebound = false;
    c.freeToPlayOnce = false;

    if (c.getType() == CardType::POWER) {
        c.id = CardId::INVALID;
        return;
    }

    if ((!headlessRngKnown || item.triggerOnUse) && player.hasStatus<PS::REBOUND>() && c.getId() != CardId::REBOUND) {
        if (player.getStatus<PS::REBOUND>() == 1) {
            rebound = true;
            player.setHasStatus<PS::REBOUND>(false);

        } else {
            player.setStatusValueNoChecks<PS::REBOUND>(1);
        }
    }

    bool spoonProc = false;
    if (item.exhaustOnUse && player.hasRelic<R::STRANGE_SPOON>()) {
        spoonProc = cardRandomRng.randomBoolean();
    }

    if (item.exhaustOnUse && !spoonProc) {
        triggerAndMoveToExhaustPile(c);
        refreshHeadlessCorruptionHand(cards.cardsInHand);

    } else {
        // targetCard.exhaustOnUseOnce = false;
        // targetCard.dontTriggerOnUseCard = false;
        // this.addToBot(new HandCheckAction());

        if (rebound) { // these methods all call resetCardBeforeMoving but it looks unnecessary
            cards.moveToDrawPileTop(c);

        } else if (c.id == CardId::TANTRUM) {
            if(headlessRngKnown)c.costForTurn=c.cost; // The Java Soul settles the shuffled copy.
            cards.shuffleIntoDrawPile(cardRandomRng, c);

        } else {
            // The game calls OnCardDrawOrDiscard here which only does two things:
            // 1. sets the damage on all shivs in hand if you have accuracy power,
            // 2. sets the cost of all skills in hand to -9 if you have corruption
            // we will handle these tasks elsewhere
            if(headlessRngKnown)c.costForTurn=c.cost; // Settled Java Soul clears temporary costs.
            cards.moveToDiscardPile(c);
            refreshHeadlessCorruptionHand(cards.cardsInHand);
        }
    }
    // TODO these must be done in the cards method itself
    // todo make Accuracy part of calculateBaseDamage

    // this.targetCard.exhaustOnUseOnce = false;
    //            this.targetCard.dontTriggerOnUseCard = false;
    //            this.addToBot(new HandCheckAction());
}

// **********************

void BattleContext::endTurn() {
#ifdef sts_assert
    assert(!endTurnQueued);
#endif //sts_assert
    // todo probably dont need a card queue item for this
    energyWasted += player.energy;
    cardQueue.pushBack(CardQueueItem::endTurnItem());
    endTurnQueued = true;
}

void BattleContext::callEndOfTurnActions() {

    // ********************* Player Relics OnPlayerEndTurn *********************

    if (player.hasRelic<R::CLOAK_CLASP>()) {
        addToBot( Actions::GainBlock(cards.cardsInHand) );
    }

    if (player.hasRelic<R::FROZEN_CORE>()) {
        if (player.hasEmptyOrb()) {
            player.channelOrb(*this, Orb::FROST);
        }
    }

    if (player.hasRelic<R::NILRYS_CODEX>()) {
        addToBot(Actions::CodexAction());
    }

    if (player.hasRelic<R::ORICHALCUM>()) {
        if (player.block <= 0) {
            addToTop(Actions::GainBlock(6));
        }
    }

    queueEndOfTurnActionsAfterCodex();
}

void BattleContext::queueEndOfTurnActionsAfterCodex() {
    if (player.hasRelic<R::STONE_CALENDAR>()) {
        if (turn == 6) {
            addToBot(Actions::DamageAllEnemy(52));
        }
    }

    // ********************* Player Powers AtEndOfTurnPreEndTurnCards *********************

    if (player.hasStatus<PS::METALLICIZE>()) {
        addToBot( Actions::GainBlock( player.getStatus<PS::METALLICIZE>()) );
    }

    if (player.hasStatus<PS::PLATED_ARMOR>()) {
        addToBot( Actions::GainBlock(player.getStatus<PS::PLATED_ARMOR>()) );
    }

    if (player.hasStatus<PS::LIKE_WATER>() && player.stance == Stance::CALM) {
        addToBot( Actions::GainBlock(player.getStatus<PS::LIKE_WATER>()) );
    }

    if (player.orbSlots) {
        addToBot(Actions::TriggerEndOfTurnOrbsAction());
    }

    // todo for cards in hand call triggerOnEndOfTurnForPlayingCard

    for (int i = 0; i < cards.cardsInHand; ++i) {

        const auto &c = cards.hand[i];

        switch (c.id) {
            case CardId::BURN:
            case CardId::DECAY:
            case CardId::DOUBT:
            case CardId::SHAME:
            case CardId::REGRET: {
                CardQueueItem item;
                item.triggerOnUse = false;
                item.regretCardCount = cards.cardsInHand;
                item.card = c;
                addToBotCard(item);
                break;
            }
            default:
                break;
        }
    }

    // todo stance onEndOfTurn
}

void BattleContext::onTurnEnding() {
    // AbstractRoom endTurn()

    // ********************* Player Powers atEndOfTurn *********************
    player.applyEndOfTurnPowers(*this);
    addToBot(Actions::ClearCardQueue());
    addToBot(Actions::DiscardAtEndOfTurn());

    cards.resetAttributesAtEndOfTurn();

    addToBot(Actions::UnnamedEndOfTurnAction());
}

void BattleContext::callEndTurnEarlySequence() {
    while (!cardQueue.isEmpty()) {
        auto item = cardQueue.popFront();
        if (item.autoplay && !item.purgeOnUse) {
            addToBot( Actions::TimeEaterPlayCardQueueItem(item) );
        }
    }
    addToTopCard(CardQueueItem::endTurnItem());
    endTurnQueued = true;
}

void BattleContext::applyEndOfRoundPowers() {
    for (int i = 0; i < monsters.monsterCount; i++) {
        auto &m = monsters.arr[i];
        if (m.isDying() || m.isEscaping()) {
            continue;
        }
        m.applyEndOfTurnTriggers(*this);
    }

    player.applyAtEndOfRoundPowers();

    for (int i = 0; i < monsters.monsterCount; i++) {
        auto &m = monsters.arr[i];
        if (m.isDying() || m.isEscaping()) {
            continue;
        }
        m.applyEndOfRoundPowers(*this);
    }
}

void BattleContext::afterMonsterTurns() {
    // ********* Enemy powers atEndOfRound *********
    if (!skipMonsterTurn) {
        applyEndOfRoundPowers();
    }

    ++turn;
    const bool skippedMonsterTurn = skipMonsterTurn;
    skipMonsterTurn = false;
    turnHasEnded = false;

    // player stance atStartOfTurn
    if (player.stance == Stance::DIVINITY) {
        addToBot(Actions::ChangeStance(Stance::NEUTRAL));
    }

    player.applyStartOfTurnRelics(*this);

    // player applyStartOfTurnPreDrawCards() // no cards implement this
    // player.applyStartOfTurnCards() // only Eviscerate implements this

    player.applyStartOfTurnPowers(*(this));

    // player.applyStartOfTurnOrbs()
    // Gold Plated Cables: at the start of the turn the first (leftmost)
    // non-empty orb triggers its passive once, whatever its type.
    if (player.hasRelic<R::GOLD_PLATED_CABLES>()) {
        const int firstIdx = player.getFirstOrbIdx();
        if (firstIdx >= 0) {
            player.triggerOrbPassive(*this, firstIdx);
        }
    }

    // Plasma orbs gain 1 Energy at the start of the turn
    {
        const int orbCount = player.getOrbCount();
        for (int i = 0; i < orbCount; ++i) {
            if (player.orbTypes[i] == Orb::PLASMA) {
                player.triggerOrbPassive(*this, i);
            }
        }
    }

    if (player.hasStatus<PS::BARRICADE>()) {

    } else if (player.hasStatus<PS::BLUR>()) {
        player.decrementStatus<PS::BLUR>();

    } else if (player.hasRelic<R::CALIPERS>()) {
        player.block = std::max(0, player.block-15);

    } else {
        player.block = 0;
    }

    if (isBattleOver) {
        return;
    }

    addToBot(Actions::DrawCards(player.cardDrawPerTurn)); // in this action, an effect queue item is added to rechard energy lol

    if (player.hasStatus<PS::DRAW_REDUCTION>()) {
        if (player.wasJustApplied<PS::DRAW_REDUCTION>()) {
            player.setJustApplied<PS::DRAW_REDUCTION>(false);
        } else {
            player.removeStatus<PS::DRAW_REDUCTION>();
            ++player.cardDrawPerTurn;
        }
    }

    player.applyStartOfTurnPostDrawRelics(*this);
    player.applyStartOfTurnPostDrawPowers(*this);

    // this has to be here because some relics check this info.
    // Headless Watcher combo actions inspect cardsPlayedThisCombat, so the
    // previous played type survives a turn boundary while turn counters reset.
    if(!headlessRngKnown)lastCardType=CardType::INVALID;
    player.cardsPlayedThisTurn = 0;
    player.attacksPlayedThisTurn = 0;
    player.skillsPlayedThisTurn = 0;
    player.cardsDiscardedThisTurn = 0;

    player.rechargeEnergy(*this); // this is called by the PlayerTurnEffect in game, I think it can be done here
    if(headlessRngKnown && !skippedMonsterTurn)addToBot({[](BattleContext &b) {
        // Fixed GameKernel waits for the next PlayerTurnEffect (2s, 1s in
        // FAST_MODE) before exposing a decision. Earlier ExhaustCardEffect
        // instances (1s) have then completed resetAttributes, including cost.
        // This is presentation settlement, NOT AbstractRoom.endTurn's reset
        // loop (which excludes exhaust). Queue it after the new turn's work;
        // END interrupted by an earlier choice must keep its source values.
        for(auto &c:b.cards.exhaustPile)if(c.id!=CardId::VAULT)c.costForTurn=c.cost;
    }});
}

void BattleContext::obtainPotion(Potion p) {
    if (potionCount == potionCapacity || player.hasRelic<R::SOZU>()) {
        return; // no empty potion slots
    }

    for (int i = 0; i < potionCapacity; ++i) {
        if (potions[i] == Potion::EMPTY_POTION_SLOT) {
            ++potionCount;
            potions[i] = p;
            return;
        }
    }

//  todo prevent this, do nothing for now
//    assert(false); // unreachable
}

void BattleContext::discardPotion(int idx) {
    potions[idx] = Potion::EMPTY_POTION_SLOT;
    --potionCount;
}

void BattleContext::drinkPotion(int idx, int target) {
    const bool hasBark = player.hasRelic<R::SACRED_BARK>();
    const Potion p = potions[idx];
    discardPotion(idx);

    // todo - dont need to add to bot because always will have nothing in actionQueue?

    switch (p) {
        case Potion::AMBROSIA:
            addToBot(Actions::ChangeStance(Stance::DIVINITY));
            break;

        case Potion::ANCIENT_POTION:
            addToBot(Actions::BuffPlayer<PS::ARTIFACT>(hasBark ? 2 : 1));
            break;

        case Potion::ATTACK_POTION:
            addToBot(Actions::DiscoveryAction(CardType::ATTACK, hasBark ? 2 : 1));
            break;

        case Potion::BLESSING_OF_THE_FORGE:
            addToBot(Actions::UpgradeAllCardsInHand());
            break;

        case Potion::BLOCK_POTION:
            addToBot(Actions::GainBlock(hasBark ? 24 : 12));
            break;


        case Potion::BLOOD_POTION: {
            int healAmt = static_cast<int>((static_cast<float>(player.maxHp * (hasBark ? 40 : 20)) / 100.0f));
            addToBot(Actions::HealPlayer(healAmt));
            break;
        }

        case Potion::BOTTLED_MIRACLE:
            addToBot(Actions::MakeTempCardInHand(CardId::MIRACLE, false, hasBark ? 4 : 2));
            break;

        case Potion::COLORLESS_POTION:
            addToBot( Actions::DiscoveryAction(CardType::STATUS, hasBark ? 2 : 1) ); // status card type is being used to indicate colorless
            break;

        case Potion::CULTIST_POTION:
            if(headlessRngKnown) {
                addToBot({[amount=hasBark?2:1](BattleContext &b) {
                    const bool first=!b.player.hasStatus<PS::RITUAL>();
                    b.player.buff<PS::RITUAL>(amount);
                    // Pinned RitualPower keeps skipFirst=true on a player:
                    // it is only consumed by the monster end-of-round path.
                    // Stacking an existing power retains its original latch.
                    if(first)b.player.setJustApplied<PS::RITUAL>(true);
                }});
            } else addToBot(Actions::BuffPlayer<PS::RITUAL>(hasBark ? 2 : 1));
            break;

        case Potion::CUNNING_POTION:
            addToBot(Actions::MakeTempCardInHand(CardId::SHIV, true, hasBark ? 6 : 3));
            break;

        case Potion::DEXTERITY_POTION:
            addToBot(Actions::BuffPlayer<PS::DEXTERITY>(hasBark ? 4 : 2));
            break;

        case Potion::DISTILLED_CHAOS: {
            const auto cardsToPlay = hasBark ? 6 : 3;
            for (int i = 0; i < cardsToPlay; ++i) {
                addToBot( Actions::PlayTopCard(monsters.getRandomMonsterIdx(cardRandomRng), false) );
            }
            break;
        }

        case Potion::DUPLICATION_POTION:
            addToBot(Actions::BuffPlayer<PS::DUPLICATION>(hasBark ? 2 : 1));
            break;

        case Potion::ELIXIR_POTION:
            if(headlessRngKnown) {
                addToBot({[](BattleContext &b) {
                    openCharacterSelection(b,CardSelectTask::ELIXIR_EXHAUST,99);
                    if(b.inputState==InputState::CARD_SELECT)b.cardSelectInfo.ornithopterHeal=b.player.hasRelic<R::TOY_ORNITHOPTER>();
                }});
            } else addToBot( Actions::ExhaustMany(10) );
            break;

        case Potion::ENERGY_POTION:
            addToBot(Actions::GainEnergy(hasBark ? 4 : 2));
            break;

        case Potion::ENTROPIC_BREW: {
            for (int i = 0; i < potionCapacity; ++i) {
                Potion randomPotion = returnRandomPotion(potionRng, player.cc, true);
                obtainPotion(randomPotion);
            }
            break;
        }

        case Potion::ESSENCE_OF_DARKNESS:
            addToBot( Actions::EssenceOfDarkness(hasBark ? 2 : 1) );
            break;

        case Potion::ESSENCE_OF_STEEL:
            addToBot( Actions::BuffPlayer<PS::PLATED_ARMOR>(hasBark ? 8 : 4) );
            break;

        case Potion::EXPLOSIVE_POTION: {
            const auto damage = hasBark ? 20 : 10;
            addToBot( Actions::DamageAllEnemy(damage) ); // todo does not having player be owner here matter?
            break;
        }

        case Potion::FEAR_POTION:
            addToBot( Actions::DebuffEnemy<MS::VULNERABLE>(target, hasBark ? 6 : 3, false) );
            break;

        case Potion::FIRE_POTION:
            addToBot( Actions::DamageEnemy(target, hasBark ? 40 : 20) );
            break;

        case Potion::FLEX_POTION:
            addToBot( Actions::BuffPlayer<PS::STRENGTH>(hasBark ? 10 : 5) );
            addToBot( Actions::DebuffPlayer<PS::LOSE_STRENGTH>(hasBark ? 10 : 5) );
            break;

        case Potion::FOCUS_POTION:
            addToBot(Actions::BuffPlayer<PS::FOCUS>(hasBark ? 4 : 2));
            break;

        case Potion::FRUIT_JUICE:
            player.increaseMaxHp(hasBark ? 10 : 5);
            break;

        case Potion::GAMBLERS_BREW:
            addToBot( Actions::GambleAction(true) );
            break;

        case Potion::GHOST_IN_A_JAR:
            addToBot(Actions::BuffPlayer<PS::INTANGIBLE>(hasBark ? 2 : 1));
            break;

        case Potion::HEART_OF_IRON:
            addToBot(Actions::BuffPlayer<PS::METALLICIZE>(hasBark ? 12 : 6));
            break;

        case Potion::LIQUID_BRONZE:
            addToBot(Actions::BuffPlayer<PS::THORNS>(hasBark ? 6 : 3));
            break;

        case Potion::LIQUID_MEMORIES:
            addToBot( Actions::BetterDiscardPileToHandAction(hasBark ? 2 : 1, CardSelectTask::LIQUID_MEMORIES_POTION) );
            break;

        case Potion::POISON_POTION:
            addToBot( Actions::DebuffEnemy<MS::POISON>(target, hasBark ? 12 : 6) );
            break;

        case Potion::POTION_OF_CAPACITY:
            addToBot( Actions::IncreaseOrbSlots(hasBark ? 4 : 2) );
            break;

        case Potion::POWER_POTION:
            haveUsedDiscoveryAction = true;
            addToBot( Actions::DiscoveryAction(CardType::POWER, hasBark ? 2 : 1) );
            break;

        case Potion::REGEN_POTION:
            addToBot(Actions::BuffPlayer<PS::REGEN>(hasBark ? 10 : 5));
            break;

        case Potion::SKILL_POTION:
            addToBot(Actions::DiscoveryAction(CardType::SKILL, hasBark ? 2 : 1));
            break;



        case Potion::SNECKO_OIL:
            addToBot(Actions::DrawCards(hasBark ? 10 : 5));
            addToBot(Actions::RandomizeHandCost());
            break;

        case Potion::SPEED_POTION:
            addToBot(Actions::BuffPlayer<PS::DEXTERITY>(hasBark ? 10 : 5));
            addToBot(Actions::DebuffPlayer<PS::LOSE_DEXTERITY>(hasBark ? 10 : 5));
            break;

        case Potion::STANCE_POTION:
            addToBot(Actions::SetState(InputState::CHOOSE_STANCE_ACTION));
            break;

        case Potion::STRENGTH_POTION:
            addToBot(Actions::BuffPlayer<PS::STRENGTH>(hasBark ? 4 : 2));
            break;

        case Potion::SWIFT_POTION:
            addToBot(Actions::DrawCards(hasBark ? 6 : 3));
            break;

        case Potion::WEAK_POTION:
            addToBot(Actions::DebuffEnemy<MS::WEAK>(target, hasBark ? 6 : 3, false));
            break;

        case Potion::SMOKE_BOMB:
            // todo make this skip the remainder of the combat
        case Potion::INVALID:
        case Potion::EMPTY_POTION_SLOT:
        case Potion::FAIRY_POTION:
        default:
            std::cerr << seed << "invalid drink potion: " << static_cast<int>(p) << std::endl;
            assert(false);
            break;
    }
    if(player.hasRelic<R::TOY_ORNITHOPTER>())addToBot(Actions::HealPlayer(5));
}

void BattleContext::enqueueHeadbuttTail(int slot,HeadbuttTail kind) {
    if(kind==HeadbuttTail::NONE || headbuttTail!=HeadbuttTail::NONE)throw std::runtime_error("unsupported_stacked_headbutt_tail");
    headbuttTail=kind;
    addToBot({[slot,kind](BattleContext &b) {
        auto &m=b.monsters.arr[slot];b.headbuttTail=HeadbuttTail::NONE;
        if(kind==HeadbuttTail::PLATED) {
            m.decrementStatus<MS::PLATED_ARMOR>();
            if(!m.hasStatus<MS::PLATED_ARMOR>() && m.id==MonsterId::SHELLED_PARASITE)m.setMove(MMID::SHELLED_PARASITE_STUNNED);
        } else if(kind==HeadbuttTail::FLIGHT) {
            if(m.isTargetable() && m.hasStatus<MS::FLIGHT>()) {
                if(m.getStatus<MS::FLIGHT>()==1)m.setMove(MMID::BYRD_STUNNED);
                m.decrementStatus<MS::FLIGHT>();
            }
        } else if(kind==HeadbuttTail::MALLEABLE || kind==HeadbuttTail::MALLEABLE_REACTIVE) {
            // onAttacked has already increased the power. The queued action
            // uses its pre-increment amount.
            if (m.isTargetable() && m.hasStatus<MS::MALLEABLE>())
                m.addBlock(m.getStatus<MS::MALLEABLE>()-1);
            if (kind==HeadbuttTail::MALLEABLE_REACTIVE) Actions::RollMove(slot).actFunc(b);
        } else if(kind==HeadbuttTail::CURL_UP) {
            m.addBlock(m.getStatus<MS::CURL_UP>());
            m.removeStatus<MS::CURL_UP>();
        } else if(kind==HeadbuttTail::LAGAVULIN_WAKE) {
            if(m.isTargetable() && m.hasStatus<MS::METALLICIZE>())m.decrementStatus<MS::METALLICIZE>(8);
        } else {
            m.removeStatus<MS::MODE_SHIFT>();m.miscInfo+=10;m.setMove(MMID::THE_GUARDIAN_DEFENSIVE_MODE);
            b.addToBot(Actions::MonsterGainBlock(slot,20));
        }
    }});
}

void BattleContext::enqueueHeadbuttGremlinHorn() {
    headbuttGremlinHorn=true;
    addToBot({[](BattleContext &b) {
        b.headbuttGremlinHorn=false;
        Actions::GainEnergy(1).actFunc(b);
    }});
    addToBot(Actions::DrawCards(1));
}

void BattleContext::drawCards(int count) {
    if (count <= 0 ||
        player.hasStatus<PS::NO_DRAW>() ||
         cards.drawPile.size() + cards.discardPile.size() == 0 ||
         cards.cardsInHand == 10 ) {
        return;
    }

    int amountToDraw = std::min(10-cards.cardsInHand, count);

    if (cards.drawPile.size() < static_cast<std::size_t>(amountToDraw)) {
        const auto temp = amountToDraw-static_cast<int>(cards.drawPile.size());
        addToTop( Actions::DrawCards(temp) );
        onShuffle();
        addToTop( Actions::EmptyDeckShuffle() );

        if (!cards.drawPile.empty()) {
            drawCards(static_cast<int>(cards.drawPile.size())); // the game adds this to top
        }
        return;
    }

    cardsDrawn += amountToDraw; // statistic for monte carlo search
    cards.draw(*this, amountToDraw);
}

void BattleContext::discardAtEndOfTurn() {
    auto retained=[&](const CardInstance &c) {
        // Java marks Equilibrium's non-Ethereal cards retained before this
        // action. The later headless shuffle runs only on the leftover hand,
        // even though no ordinary discard is scheduled.
        const bool equilibrium=headlessRngKnown && player.hasStatus<PS::EQUILIBRIUM>() && !c.isEthereal();
        return (equilibrium || c.hasSelfRetain() || c.retain) && (headlessRngKnown || !c.isEthereal());
    };
    int retainCount = 0;
    for (int i = 0; i < cards.cardsInHand; ++i) {
        auto c = cards.hand[i];
        if (retained(c)) {
          if(!headlessRngKnown) {
            if(c.id==CardId::PERSEVERANCE)c.specialData+=c.upgraded?3:2;
            if(c.id==CardId::WINDMILL_STRIKE)c.specialData+=c.upgraded?5:4;
            if(c.id==CardId::SANDS_OF_TIME)c.updateCost(-1);
            if(player.hasStatus<PS::ESTABLISHMENT>())c.updateCost(-player.getStatus<PS::ESTABLISHMENT>());
          } else cards.notifyRemoveFromHand(c);
            cards.limbo[retainCount++] = c;
        }
    }
    if (retainCount > 0) {
        addToTop(Actions::RestoreRetainedCards(retainCount));

        int placeIdx = 0;
        for (int i = 0; i < cards.cardsInHand; ++i) {
            auto c = cards.hand[i];
            if (retained(c)) {
                continue;
            } else {
                cards.hand[placeIdx++] = cards.hand[i];
            }
        }
        cards.cardsInHand -= retainCount;
    }

    if (!player.hasRelic<R::RUNIC_PYRAMID>() && !player.hasStatus<PS::EQUILIBRIUM>()) {
        addToTop(Actions::DiscardAtEndOfTurnHelper());
    }

    std::vector<int> triggerOrder;
    for(int i=0;i<cards.cardsInHand;++i)triggerOrder.push_back(i);
    if(headlessRngKnown)java::Collections::shuffle(triggerOrder.begin(),triggerOrder.end(),java::Random(headlessRng.randomLong()));
    for (int i : triggerOrder) {
        const auto &c = cards.hand[i];
        if (c.isEthereal()) {
            if(headlessRngKnown && c.id==CardId::GHOSTLY_ARMOR) {
                addToTop({[](BattleContext &b){
                    // Ghostly Armor's hook queues ExhaustAllEtherealAction;
                    // that action visits the *current* hand in source order.
                    for(int j=0;j<b.cards.cardsInHand;++j)
                        if(b.cards.hand[j].isEthereal())
                            b.addToTop(Actions::ExhaustSpecificCardInHand(j,b.cards.hand[j].uniqueId));
                }});
            } else addToTop(Actions::ExhaustSpecificCardInHand(i, c.uniqueId));
        }
    }

}

void BattleContext::discardAtEndOfTurnHelper() {
    if (outcome != Outcome::UNDECIDED) {
        return;
    }

    int temp = cards.cardsInHand;
    for (int i = temp-1; i >= 0; --i) {
        cards.notifyRemoveFromHand(cards.hand[i]);
        cards.moveToDiscardPile(cards.hand[i]);
        // Java's moveToDiscardPile triggers onCardDrawOrDiscard after moving
        // the top card. Corruption settles the remaining hand, not that card.
        refreshHeadlessCorruptionHand(i);
        ++player.cardsDiscardedThisTurn;
    }
    cards.cardsInHand = 0;
}

void BattleContext::playTopCardInDrawPile(int monsterTargetIdx, bool exhausts) {
    if (cards.drawPile.empty()) {
        if (!cards.discardPile.empty()) {
            addToTop( Actions::PlayTopCard(monsterTargetIdx, exhausts) );
            if (headlessRngKnown) onShuffle();
            addToTop( Actions::EmptyDeckShuffle() );
        }
        return;
    }

    CardQueueItem item(cards.popFromDrawPile(), monsterTargetIdx, player.energy);
    // A queued autoplay exposes its printed exhaust property before useCard.
    item.exhaustOnUse = exhausts || (headlessRngKnown && item.card.doesExhaust());
    item.autoplay = true;
    item.freeToPlay = true; // todo remove the autoplay boolean? added this instead
    // PlayTopCardAction queues NewQueueCardAction(... immediateCard=false).
    // Multiple potion actions may remove cards before the card queue drains;
    // preserve their FIFO order so Deep Breath reshuffles the same identities.
    if(headlessRngKnown)addToBotCard(item);
    else addToTopCard(item);
}

void BattleContext::moveToHandHelper(CardInstance c) {
    // This helper also moves existing cards from discard, exhaust and draw.
    // Creation effects configure new cards before calling it; Master Reality
    // must not upgrade cards merely because they return to the hand.
    if (cards.cardsInHand < 10) {
        // Java's Corruption onCardDraw hook is only for drawn cards.
        // Creating/moving a card into hand keeps its cost until the next
        // onCardDrawOrDiscard callback.
        if (!headlessRngKnown && player.hasStatus<PS::CORRUPTION>() && c.getType() == CardType::SKILL) {
            c.setCostForTurn(-9);
        }
        cards.moveToHand(c);
    } else {
        cards.moveToDiscardPile(c);
    }
}

void BattleContext::configureCostsOnNewCard(CardInstance &c) const {
    if(player.hasStatus<PS::MASTER_REALITY>() && !c.isUpgraded() && c.canUpgrade())c.upgrade();
    if (c.getId() != CardId::FORCE_FIELD) {
        return;
    }

    const int appliedPowerDiscounts = std::max(0, static_cast<int>(c.specialData));
    const int missingDiscounts = std::max(
        0, powersPlayedThisCombat - appliedPowerDiscounts
    );
    if (missingDiscounts > 0) {
        c.updateCost(-missingDiscounts);
        c.specialData = static_cast<std::int16_t>(powersPlayedThisCombat);
    }
}

void BattleContext::exhaustSpecificCardInHand(int idx, std::int16_t uniqueId) {

    int foundIdx = -1;

    if (idx < cards.cardsInHand && cards.hand[idx].uniqueId == uniqueId) {
        foundIdx = idx;
    } else {
        for (int i = 0; i < cards.cardsInHand; ++i) {
            if (cards.hand[i].uniqueId == uniqueId) {
               foundIdx = i;
               break;
            }
        }
    }

    if (foundIdx == -1) {
        std::cerr << "exhaustSpecificCardInHand: card not found in hand\n";
        return;
    }

    cards.notifyRemoveFromHand(cards.hand[foundIdx]);
    triggerAndMoveToExhaustPile(cards.hand[foundIdx]);
    --cards.cardsInHand;

    for (int i = foundIdx; i < cards.cardsInHand; ++i) {
        cards.hand[i] = cards.hand[i+1];
    } // todo fixed the cached variables in cardmanager
    refreshHeadlessCorruptionHand(cards.cardsInHand);
}

void BattleContext::restoreRetainedCards(int count) {
    for (int i = 0; i < count; ++i) {
        auto &c = cards.limbo[i];
        if(headlessRngKnown) {
            if(c.id==CardId::PERSEVERANCE)c.specialData+=c.upgraded?3:2;
            if(c.id==CardId::WINDMILL_STRIKE)c.specialData+=c.upgraded?5:4;
            if(c.id==CardId::SANDS_OF_TIME)c.updateCost(-1);
            if(player.hasStatus<PS::ESTABLISHMENT>())c.updateCost(-player.getStatus<PS::ESTABLISHMENT>());
        }
        // check that c retained or self retained?
        c.retain = false;
        if(headlessRngKnown)cards.moveToHand(c);else cards.hand[cards.cardsInHand++] = c;
    }
}

void BattleContext::exhaustTopCardInHand() {
    if (cards.cardsInHand <= 0) {
        std::cerr << "exhaustTopCardInHand: no cards in hand";
        return;
    }

    auto &c = cards.hand[--cards.cardsInHand];
    cards.notifyRemoveFromHand(c);
    triggerAndMoveToExhaustPile(c);
    refreshHeadlessCorruptionHand(cards.cardsInHand);
}

//void BattleContext::incrementDiscard() { // not for end of turn
//    player.cardsDiscardedThisTurn++;
//    if (!turnHasEnded) {
//        // todo
//    }
//
////    ++totalDiscardedThisTurn;
////    if (!AbstractDungeon.actionManager.turnHasEnded && !endOfTurn) {
////        AbstractDungeon.player.updateCardsOnDiscard();
////        Iterator var1 = AbstractDungeon.player.relics.iterator();
////
////        while(var1.hasNext()) {
////            AbstractRelic r = (AbstractRelic)var1.next();
////            r.onManualDiscard();
////        }
////    }
//}

void BattleContext::triggerOnEndOfTurnForPlayingCards() {
//
//    bool foundCurse;
//    do {
//        foundCurse = false;
//
//        for (int i = 0; i <= hand.size(); ++i) {
//            switch (hand[i].id) {
//                case CardId::DECAY:
//                    addToTop(Actions::DamagePlayer(2));
//                    foundCurse = true;
//                    break;
//
//                case CardId::DOUBT:
//                    addToTop( Actions::DebuffPlayer<PS::WEAK>(1) );
//                    foundCurse = true;
//                    break;
//
//                case CardId::SHAME:
//                    addToTop( Actions::DebuffPlayer<PS::FRAIL>(1) );
//                    foundCurse = true;
//                    break;
//
//                case CardId::REGRET:
//                    addToTop( Actions::PlayerLoseHp(hand.size(), true) );
//                    foundCurse = true;
//                    break;
//
//                case CardId::BURN:
//                    addToTop( Actions::DamagePlayer(hand[i].upgraded ? 4 : 2) );
//                    foundCurse = true;
//                    break;
//
//                default:
//                    break;
//            }
//
//            if (foundCurse) {
//                hand.removeCardAtIdx(i);
//            }
//
//        }
//
//    } while (foundCurse);

}

void BattleContext::triggerOnOtherCardPlayed(const CardInstance &usedCard) {
    for(int i=0;i<monsters.monsterCount;++i)if(monsters.arr[i].isTargetable() && monsters.arr[i].hasStatus<MS::CHOKED>())
        addToBot({[i,amount=monsters.arr[i].getStatus<MS::CHOKED>()](BattleContext &b){
            auto &m=b.monsters.arr[i];
            if(m.isTargetable())m.damageUnblockedHelper(b,m.hasStatus<MS::INTANGIBLE>()?1:amount);
        }});
    int painCount = cards.handPainCount;
    if (usedCard.getId() == CardId::PAIN) {
        --painCount;
    }
    for (int i = 0; i < painCount; ++i) {
        addToTop(Actions::PlayerLoseHp(1));
    }

    const auto thousandCuts = player.getStatus<PS::THOUSAND_CUTS>();
    if (thousandCuts) {
        addToBot(Actions::DamageAllEnemy(thousandCuts));
    }
}

int BattleContext::calculateCardDamage(const CardInstance &card, int targetIdx, int baseDamage) const {

    auto damage = static_cast<float>(baseDamage);

    // ****** Player Relics AtDamageModify ******

    if (player.hasRelic<R::STRIKE_DUMMY>() && card.isStrikeCard()) {
        damage += 3;
    }

    if (player.hasRelic<R::WRIST_BLADE>() && card.costForTurn == 0) {
        damage += 4;
    }


    // ****** Player Powers AtDamageGive ******

    damage += static_cast<float>(player.getStatus<PS::STRENGTH>());

    if (player.hasStatus<PS::VIGOR>()) {
        damage += static_cast<float>(player.getStatus<PS::VIGOR>());
    }

    if (player.hasStatus<PS::DOUBLE_DAMAGE>()) {
        damage *= 2;
    }

    if (player.hasStatus<PS::PEN_NIB>()) {
        damage *= 2;
    }

    if (player.hasStatus<PS::WEAK>()) {
        damage *= .75f;
    }

    // ****** Stance AtDamageGive ******

    if (player.stance == Stance::WRATH) {
        damage *= 2;
    } else if (player.stance == Stance::DIVINITY) {
        damage *= 3;
    }

    // ****** Enemy Powers AtDamageReceive ******
    const Monster &monster = monsters.arr[targetIdx];

    if (monster.hasStatus<MS::SLOW>()) {
        damage *= 1 + static_cast<float>(monster.getStatus<MS::SLOW>()) * 0.1f;
    }

    if (monster.hasStatus<MS::VULNERABLE>()) {
        if (player.hasRelic<R::PAPER_PHROG>()) {
            damage *= 1.75f;
        } else {
            damage *= 1.5f;
        }
    }


    // ****** Player Powers AtDamageGiveFinal ****** (none ?)
    // ****** Monster Powers AtDamageReceiveFinal ******

    if (monster.hasStatus<MS::FLIGHT>()) {
        damage *= .5;
    }

    if (monster.hasStatus<MS::INTANGIBLE>() && (!headlessRngKnown || damage>0)) {
        damage = std::max(damage, 1.0f);
    }

    return std::max(0, static_cast<int>(damage));
}

int BattleContext::calculateCardBlock(int baseBlock) const {
    if (player.hasStatus<PS::NO_BLOCK>()) {
        return 0;
    }

    int block = baseBlock;
    if (player.hasStatus<PS::DEXTERITY>()) {
        block = std::max(0, block + player.getStatus<PS::DEXTERITY>());
    }

    if (headlessRngKnown) block=std::max(0,block);
    if (player.hasStatus<PS::FRAIL>()) {
        return block * 3 / 4;
    }

    return block;
}

void BattleContext::queuePurgeCard(const CardInstance &c, int target, bool outsideLimbo) {
    CardQueueItem item;
    item.card = c;
    item.purgeOnUse = true;
    item.copyOutsideLimbo = outsideLimbo;
    item.target = target;
    item.energyOnUse = curCardQueueItem.energyOnUse;
    item.ignoreEnergyTotal = true;
    item.autoplay = true;
    addPurgeCardToCardQueue(item);
}

void BattleContext::updatePowerOrderOnNewApplication(PlayerStatus added) {
    if (added==PS::STORM) miscBits.reset(STORM_BEFORE_HEX);
    if (added==PS::HEX) miscBits.set(STORM_BEFORE_HEX,player.hasStatus<PS::STORM>());
    if (added==PS::MAGNETISM) {
        miscBits.reset(MAGNETISM_BEFORE_HELLO);
        miscBits.reset(MAGNETISM_BEFORE_CREATIVE);
    }
    if (added==PS::HELLO_WORLD) {
        miscBits.set(MAGNETISM_BEFORE_HELLO,player.hasStatus<PS::MAGNETISM>());
        miscBits.reset(HELLO_BEFORE_CREATIVE);
    }
    if (added==PS::CREATIVE_AI) {
        miscBits.set(HELLO_BEFORE_CREATIVE,player.hasStatus<PS::HELLO_WORLD>());
        miscBits.set(MAGNETISM_BEFORE_CREATIVE,player.hasStatus<PS::MAGNETISM>());
    }
    if (added==PS::WRAITH_FORM) {
        miscBits.reset(WRAITH_BEFORE_FLEX);
        miscBits.reset(WRAITH_BEFORE_RETAIN);
    }
    if (added==PS::WELL_LAID_PLANS) {
        miscBits.set(WRAITH_BEFORE_RETAIN,player.hasStatus<PS::WRAITH_FORM>());
        for(int i=0;i<3;++i)miscBits.reset(BOMB_AFTER_RETAIN_1+i);
    }
    if (added==PS::LOSE_STRENGTH) miscBits.set(WRAITH_BEFORE_FLEX,player.hasStatus<PS::WRAITH_FORM>());
}

void BattleContext::addPurgeCardToCardQueue(const CardQueueItem &item) {
    if (cardQueue.size > 0) {
        auto temp = cardQueue.front();
        cardQueue.front() = item;
        cardQueue.pushFront(temp);
    } else {
        cardQueue.pushFront(item);
    }

}

void BattleContext::noOpRollMove() {
    aiRng.random(99);
}

void BattleContext::onManualDiscard(const CardInstance &c) {
    if(player.hasRelic<R::TOUGH_BANDAGES>())addToBot(Actions::GainBlock(3));
    if(player.hasRelic<R::TINGSHA>())addToBot(Actions::DamageRandomEnemy(3));
    if (!turnHasEnded && player.hasRelic<R::HOVERING_KITE>() && !player.hoveringKiteTriggered) {
        player.hoveringKiteTriggered = true;
        addToBot(Actions::GainEnergy(1));
    }
    for(int i=0;i<cards.cardsInHand;++i)if(cards.hand[i].id==CardId::EVISCERATE)
        cards.hand[i].costForTurn=std::max(0,int(cards.hand[i].costForTurn)-1);
    for(auto *pile:{&cards.drawPile,&cards.discardPile})for(auto &card:*pile)
        if(card.id==CardId::EVISCERATE)card.costForTurn=std::max(0,int(card.costForTurn)-1);
    if (c.getId() == CardId::TACTICIAN) {
        player.gainEnergy(c.isUpgraded() ? 2 : 1);
    } else if (c.getId() == CardId::REFLEX) {
        addToBot( Actions::DrawCards(c.isUpgraded() ? 3 : 2) );
    }
}

void BattleContext::onShuffle() {
    auto sundial=[&] {
        if (player.sundialCounter == 2) {
            player.sundialCounter = 0;
            addToBot( Actions::GainEnergy(2) );
        } else {
            ++player.sundialCounter;
        }
    };
    if (headlessRngKnown) {
        // EmptyDeckShuffleAction invokes onShuffle in acquisition order.
        for (auto relic:headlessShuffleRelics) {
            if (relic==R::THE_ABACUS) addToBot(Actions::GainBlock(6));
            else if (relic==R::SUNDIAL) sundial();
            else if (relic==R::MELANGE) addToBot({[](BattleContext &b){
                openCharacterSelection(b,CardSelectTask::SCRY,3);
                if(b.inputState==InputState::CARD_SELECT)b.cardSelectInfo.headlessShuffleScry=true;
            }});
        }
    } else {
        if (player.hasRelic<R::THE_ABACUS>()) addToBot(Actions::GainBlock(6));
        if (player.hasRelic<R::SUNDIAL>()) sundial();
    }
}

void BattleContext::triggerAndMoveToExhaustPile(CardInstance c) {
    // player relics onExhaust
    // player powers onExhaust
    // (the card).triggerOnExhaust

    if (player.hasRelic<R::CHARONS_ASHES>()) {
        addToTop(Actions::DamageAllEnemy(3));
    }

    if (player.hasRelic<R::DEAD_BRANCH>()){
        CardId id = getTrulyRandomCardInCombat(cardRandomRng, player.cc);
        addToBot(Actions::MakeTempCardInHand(id));
    }

    if (player.hasStatus<PS::DARK_EMBRACE>()) {
        addToBot(Actions::DrawCards(player.getStatus<PS::DARK_EMBRACE>()));
    }

    if (player.hasStatus<PS::FEEL_NO_PAIN>()) {
        addToBot(Actions::GainBlock(player.getStatus<PS::FEEL_NO_PAIN>()));
    }

    if (c.getId() == CardId::NECRONOMICURSE) {
        addToBot(Actions::MakeTempCardInHand(CardId::NECRONOMICURSE));
    }

    if (c.getId() == CardId::SENTINEL) {
        player.gainEnergy(c.isUpgraded() ? 3 : 2); // the game adds to bot here
    }

    if(headlessSettledExhaust || (headlessRngKnown && (c.id==CardId::CHRYSALIS || c.id==CardId::METAMORPHOSIS)
            && curCardQueueItem.card.uniqueId==c.uniqueId))
        c.costForTurn=c.cost;
    cards.moveToExhaustPile(c);
}

void BattleContext::mummifiedHandOnUsePower() {
    fixed_list<int,10> matchingIdxList;

    for (int i = 0; i < cards.cardsInHand; ++i) {
        const auto &c = cards.hand[i];
        bool canPick = c.cost > 0 && c.costForTurn > 0 && !c.freeToPlayOnce;
        if (canPick) {
            matchingIdxList.push_back(i);
        }
    }

    if (matchingIdxList.empty()) {
        return;
    }

    for (int i = matchingIdxList.size()-1; i >= 0; --i) {
        const auto uniqueId = cards.hand[matchingIdxList[i]].getUniqueId();
        if ((headlessRngKnown && curCardQueueItem.card.getUniqueId() == uniqueId) || cardQueue.containsCardWithId(uniqueId)) {
            matchingIdxList.remove(i);
        }
    }

    if (matchingIdxList.empty()) {
        return;
    }

    const int selectedListIdx = cardRandomRng.random(0,matchingIdxList.size()-1);
    const int selectedHandIdx = matchingIdxList[selectedListIdx];
    cards.hand[selectedHandIdx].setCostForTurn(0);
}

void BattleContext::openCodexScreen(std::array<CardId, 3> codexCards) {
    inputState = InputState::CARD_SELECT;
    cardSelectInfo.cardSelectTask = CardSelectTask::CODEX;
    cardSelectInfo.pickCount = 1;
    cardSelectInfo.canPickAnyNumber = false;
    cardSelectInfo.canPickZero = true;
    cardSelectInfo.cards = codexCards;
}

void BattleContext::openDiscoveryScreen(std::array<CardId, 3> discoveryCards, int copyCount) {
    inputState = InputState::CARD_SELECT;
    cardSelectInfo.cardSelectTask = CardSelectTask::DISCOVERY;
    cardSelectInfo.pickCount = 1;
    cardSelectInfo.canPickAnyNumber = false;
    cardSelectInfo.canPickZero = false;
    cardSelectInfo.cards = discoveryCards;
    cardSelectInfo.discovery_CopyCount() = copyCount;
}

void BattleContext::openToolboxScreen(std::array<CardId, 3> toolboxCards) {
    inputState = InputState::CARD_SELECT;
    cardSelectInfo.cardSelectTask = CardSelectTask::TOOLBOX;
    cardSelectInfo.pickCount = 1;
    cardSelectInfo.canPickAnyNumber = false;
    cardSelectInfo.canPickZero = false;
    cardSelectInfo.cards = toolboxCards;
}

void BattleContext::openSimpleCardSelectScreen(CardSelectTask task, int count) {
    inputState = InputState::CARD_SELECT;
    cardSelectInfo.cardSelectTask = task;
    cardSelectInfo.pickCount = count;
    cardSelectInfo.canPickAnyNumber = false;
    cardSelectInfo.canPickZero = false;
}



void BattleContext::chooseArmamentsCard(int handIdx) {
    // todo cleaner solution

    fixed_list<CardInstance,10> validCards;
    fixed_list<CardInstance,10> invalidCards;
    for (int i = 0; i < cards.cardsInHand; ++i) {
        const auto &c = cards.hand[i];
        if (i == handIdx) {
            continue;
        }
        if (c.canUpgrade()) {
            validCards.push_back(c);
        } else {
            invalidCards.push_back(c);
        }
    }

    CardInstance cardToUpgrade = cards.hand[handIdx];
    cardToUpgrade.upgrade();

    int i = 0;
    for (auto c : validCards) {
        cards.hand[i++] = c;
    }
    cards.hand[i++] = cardToUpgrade;
    for (auto c : invalidCards) {
        cards.hand[i++] = c;
    }

}

void BattleContext::chooseCodexCard(CardId id) {
    CardInstance c(id);
    c.uniqueId = static_cast<std::int16_t>(cards.nextUniqueCardId++);
    cards.notifyAddCardToCombat(c);
    cards.shuffleIntoDrawPile(cardRandomRng, c);
}

void BattleContext::chooseDualWieldCard(int handIdx) {

    // dual wield is so fucking buggy
    // if you dual wield a ritual dagger:
    // when there is no choice on which card to pick, the first one will change the card in the deck
    // when there **is** a choice on which card to pick, neither will change the card in the deck XDD

    const int copyCount = cardSelectInfo.dualWield_CopyCount();
    CardInstance dualWieldCard = cards.hand[handIdx];

    // todo cleaner solution

    fixed_list<CardInstance,10> validCards;
    fixed_list<CardInstance,10> invalidCards;
    for (int i = 0; i < cards.cardsInHand; ++i) {
        const auto &c = cards.hand[i];
        if (i == handIdx) {
            continue;
        }
        if (c.getType() == CardType::ATTACK || c.getType() == CardType::POWER) {
            validCards.push_back(c);
        } else {
            invalidCards.push_back(c);
        }
    }


    int i = 0;
    for (auto c : validCards) {
        cards.hand[i++] = c;
    }
    for (auto c : invalidCards) {
        cards.hand[i++] = c;
    }

    dualWieldCard.uniqueId = static_cast<std::int16_t>(cards.nextUniqueCardId++); // dual wield buggy
    cards.hand[i++] = dualWieldCard;

    for (int x = 0; x < copyCount; ++x) {
        if (cards.cardsInHand + 1 <= CardManager::MAX_HAND_SIZE) {
            cards.createTempCardInHand(dualWieldCard);

        } else {
            cards.createTempCardInDiscard(dualWieldCard);

        }
    }

}

void BattleContext::chooseDiscardToHandCard(int discardIdx, bool zeroCost) {
    if (cards.cardsInHand >= CardManager::MAX_HAND_SIZE) return;
    CardInstance c = cards.discardPile[discardIdx];
    cards.removeFromDiscard(discardIdx);
    if (zeroCost) {
        c.setCostForTurn(0);
    }
    moveToHandHelper(c);
}

void BattleContext::chooseDiscoveryCard(CardId id) {
    const auto discoveryAmount = cardSelectInfo.data0;
    if(cardSelectInfo.headlessDiscovery) {
        // DiscoveryAction.update generates three fresh candidates *before*
        // checking its duration/retrieveCard on every tick. The opening tick
        // was already simulated. GameKernel uses 1/60 and tickDuration's
        // strict < 0 test; float iteration matches the JVM's rounding.
        constexpr float dt=1.f/60.f;
        for(float remaining=.25f-dt;remaining>=0;remaining-=dt)
            (void)sts::generateDiscoveryCards(cardRandomRng,player.cc,cardSelectInfo.discoverySourceType);
    }
    CardInstance c(id);
    configureCostsOnNewCard(c);
    c.setCostForTurn(0);

    for (int i = 0; i < discoveryAmount; ++i) {
        if (cards.cardsInHand + 1 <= CardManager::MAX_HAND_SIZE) {
            if (player.hasStatus<PS::CORRUPTION>() && c.getType() == CardType::SKILL) {
                c.setCostForTurn(-9);
            }
            cards.createTempCardInHand(c);

        } else {
            cards.createTempCardInDiscard(c);
        }
    }
}

void BattleContext::chooseToolboxCard(CardId id) {
    CardInstance c(id);
    configureCostsOnNewCard(c);
    if (cards.cardsInHand + 1 <= CardManager::MAX_HAND_SIZE) {
        if (player.hasStatus<PS::CORRUPTION>()
            && c.getType() == CardType::SKILL) {
            c.setCostForTurn(-9);
        }
        cards.createTempCardInHand(c);
    } else {
        cards.createTempCardInDiscard(c);
    }
}

void BattleContext::chooseExhaustOneCard(int handIdx) {
    auto c = cards.hand[handIdx];
    cards.removeFromHandAtIdx(handIdx);
    triggerAndMoveToExhaustPile(c);
}


void BattleContext::chooseExhumeCard(int exhaustIdx) {
    // todo game handles corruption here
    auto c = cards.exhaustPile[exhaustIdx];
    cards.removeFromExhaustPile(exhaustIdx);
    cards.notifyAddCardToCombat(c);

    moveToHandHelper(c);
}

void BattleContext::chooseForethoughtCard(int handIdx) {
    if (cards.hand[handIdx].cost > 0) {
        cards.hand[handIdx].freeToPlayOnce = true;
    }

    if(headlessRngKnown)cards.hand[handIdx].costForTurn=cards.hand[handIdx].cost;
    cards.insertToDrawPile(0, cards.hand[handIdx]);
    cards.removeFromHandAtIdx(handIdx);
}

void BattleContext::chooseHeadbuttCard(int discardIdx) {
#ifdef sts_asserts
    assert(discardIdx >= 0 && discardIdx < cards.discardPile.size());
#endif
    cards.moveToDrawPileTop(cards.discardPile[discardIdx]);
    cards.removeFromDiscard(discardIdx);
}

void BattleContext::chooseRecycleCard(int handIdx) {
#ifdef sts_asserts
    assert(handIdx >= 0 && handIdx < cards.cardsInHand);
#endif
    // Exhaust a card. Gain energy equal to its cost.
    const auto &c = cards.hand[handIdx];
    if (c.costForTurn == -1) {
        player.gainEnergy(player.energy);
    } else if (c.costForTurn > 0) {
        player.gainEnergy(c.costForTurn);
    }
    triggerAndMoveToExhaustPile(c);
    cards.removeFromHandAtIdx(handIdx);
}

void BattleContext::chooseWarcryCard(int handIdx) {
#ifdef sts_asserts
    assert(handIdx >= 0 && handIdx < cards.cardsInHand);
#endif
    cards.moveToDrawPileTop(cards.hand[handIdx]);
    cards.removeFromHandAtIdx(handIdx);
}

void BattleContext::chooseDrawToHandCards(const int *idxs, int cardCount) {
    for (int i = 0; i < cardCount; ++i) {
        const auto drawIdx = idxs[i];
        auto c = cards.drawPile[drawIdx];
        cards.removeFromDrawPileAtIdx(drawIdx);
        moveToHandHelper(c);
    }
}

void BattleContext::chooseExhaustCards(const fixed_list<int, 10> &idxs) {
    if (idxs.empty()) {
        return;
    }
    auto listCopy = idxs;
    std::sort(listCopy.begin(), listCopy.end(), [](auto a, auto b) { return b < a; });

    // assume idxs is sorted in descending order
    for (const auto handIdx : listCopy) {
        auto c = cards.hand[handIdx];
        cards.removeFromHandAtIdx(handIdx);
        triggerAndMoveToExhaustPile(c);
    }
}

void BattleContext::chooseGambleCards(const fixed_list<int, 10> &idxs) {
    if (idxs.empty()) {
        return;
    }
    auto listCopy = idxs;
    std::sort(listCopy.begin(), listCopy.end(), [](auto a, auto b) { return b < a; });

    // assume idxs is sorted in descending order
    addToTop( Actions::DrawCards(listCopy.size()) );
    for (const auto handIdx : listCopy) {
        auto c = cards.hand[handIdx];
        cards.removeFromHandAtIdx(handIdx);
        cards.moveToDiscardPile(c);
        onManualDiscard(c);
    }
}


namespace sts {


    void printRngCounters(std::ostream &os, const BattleContext &bc) {
        const std::string separator = " ";
        os << '\t';

        os << "aiRng: " << bc.aiRng.counter << separator;
        os << "cardRandomRng: " << bc.cardRandomRng.counter << separator;
        os << "shuffleRng: " << bc.shuffleRng.counter << separator;
        os << "miscRng: " << bc.miscRng.counter << separator;
        os << "monsterHpRng: " << bc.monsterHpRng.counter << separator;
        os << "potionRng: " << bc.potionRng.counter << separator;

        os << '\n';
    }

    void printPotions(std::ostream &os, const BattleContext &bc) {
        const auto s = "\n\t";
        os << "\t" << "potionCount: " << bc.potionCount;
        os << s << "potionCapacity: " << bc.potionCapacity;

        os << s << "{ ";
        for (int i = 0; i < bc.potionCapacity; ++i) {
            os << getPotionName(bc.potions[i]) << ", ";
        }
        os << "}\n";
    }

    std::ostream& operator<<(std::ostream &os, const BattleContext &bc) {
        os << "BattleContext: {\n";
        printPotions(os, bc);
        printRngCounters(os, bc);

        os << "\tactionQueueSize: " << bc.actionQueue.size
            << ", cardQueueSize: " << bc.cardQueue.size
            << ", turn: " << bc.turn
            << ", ascension " << bc.ascension
            << ", loopCount: " << bc.loopCount
            << ", sum: " << bc.sum
            << ", seed: " << bc.seed
            << "\n";

        const std::string s = "\n\t";
        os << "MonsterGroup { ";
        os << s << "monsterCount: " << bc.monsters.monsterCount;
        os << s << "monstersAlive: " << bc.monsters.monstersAlive;
        os << s << "extraRollMoveOnTurnBits: " << bc.monsters.extraRollMoveOnTurn.to_string();

        for (int i = 0; i < bc.monsters.monsterCount; ++i) {
            const auto &m = bc.monsters.arr[i];

            os << s << "{";
            os << m.idx << " " << sts::monsterIdEnumNames[(int) m.id]
               << " hp:(" << m.curHp << "/" << m.maxHp << ")"
               << " block:(" << m.block << ") statusEffects:{";

            bool havePrint = false;
            if (m.getStatusInternal(MS::STRENGTH)) {
                os << '(' << enemyStatusStrings[(int)MS::STRENGTH] << "," << m.getStatusInternal(MS::STRENGTH) << ")";
                havePrint = true;
            }
            for (int statusIdx = static_cast<int>(MS::ARTIFACT); statusIdx <= static_cast<int>(MS::STASIS); ++statusIdx) {
                const auto sStatus = static_cast<MS>(statusIdx);
                if (sStatus != MonsterStatus::STRENGTH && m.getStatusInternal(sStatus)) {
                    if (havePrint) {
                        os << ", ";
                    }
                    havePrint = true;
                    os << '(' << enemyStatusStrings[statusIdx];
                    if (!isBooleanPower(sStatus)) {
                        os << "," << m.getStatusInternal(sStatus);
                    }
                    os << ")";
                }
            }
            os << "}";

            os << " halfDead: " << m.halfDead
               << ", moveHistory: { " << monsterMoveStrings[(int) m.moveHistory[0]] << ", " << monsterMoveStrings[(int) m.moveHistory[1]] << "}";

            std::string nextActionDamage = "0x0";
            if (m.isAttacking()) {
                const auto info = m.getMoveBaseDamage(bc);
                const auto damage = m.calculateDamageToPlayer(bc, info.damage);
                nextActionDamage = std::to_string(damage) + "x" + std::to_string(info.attackCount);
            }

            os << " nextActionDamage: " << nextActionDamage
               << " miscInfo: " << m.miscInfo
               << " uniquePower0: " << m.uniquePower0
               << " uniquePower1: " << m.uniquePower1
               << "}";
        }
        os << "\n}\n";
        os << bc.player;
        os << "chosen class:(" << static_cast<int>(bc.player.cc) << ")\n";
        os << bc.cards;
        os << "}\n";
        return os;
    }


}
