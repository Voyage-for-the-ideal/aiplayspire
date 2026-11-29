#include "TurnSearch.h"
#include "sim/search/ActionEnumerator.h"
#include "sim/search/ExpertKnowledge.h"
#include "sim/search/CharacterStrategy.h"
#include "sim/search/BattleEvaluator.h"
#include "combat/ExecutionBudget.h"
#include "combat/CharacterSelection.h"
#include <algorithm>
#include <deque>
#include <memory>
#include <optional>
#include <queue>
#include <string_view>
#include <unordered_set>

using namespace sts;
using SA=sts::search::Action;
using AT=sts::search::ActionType;
namespace bridge {
namespace {
using PathId=std::uint32_t;
struct PathLink {PathId parent;SA action;};
using StateBytes=std::vector<std::uint8_t>;
struct StateBytesHash {
    std::size_t operator()(const StateBytes &key) const noexcept {
        return std::hash<std::string_view>{}({reinterpret_cast<const char *>(key.data()),key.size()});
    }
};
using SeenStates=std::unordered_set<StateBytes,StateBytesHash>;

template<class F> void available(const BattleContext &b,F f) {
    for(int i=0;i<b.cards.cardsInHand;++i) f(b.cards.hand[i]);
    for(const auto &c:b.cards.drawPile) f(c);
    for(const auto &c:b.cards.discardPile) f(c);
}
bool has(const BattleContext &b,CardId id) { bool found=false; available(b,[&](const auto &c){found|=c.id==id;}); return found; }
int power(const BattleContext &b,PS p) {
    if(p==PS::BARRICADE)return b.player.hasStatus<PS::BARRICADE>();
    if(p==PS::CORRUPTION)return b.player.hasStatus<PS::CORRUPTION>();
    if(p==PS::ELECTRO)return b.player.hasStatus<PS::ELECTRO>();
    auto it=b.player.statusMap.find(p);return it==b.player.statusMap.end()?0:it->second;
}
int enemyHp(const BattleContext &b) {
    int hp=0; for(int i=0;i<b.monsters.monsterCount;++i) {
        const auto &m=b.monsters.arr[i]; hp+=std::max(0,m.curHp);
        if(m.hasStatus<MS::BARRICADE>()) hp+=std::max(0,m.block);
        if(m.id==MonsterId::AWAKENED_ONE && m.miscInfo==0) hp+=m.maxHp;
    } return hp;
}
int incoming(const BattleContext &b, int *threat=nullptr) {
    int block=std::max(0,b.player.block),buffer=std::max(0,power(b,PS::BUFFER)),loss=0,other=0;
    for(int i=0;i<b.monsters.monsterCount;++i) {
        const auto &m=b.monsters.arr[i]; if(!m.isTargetable()) continue;
        const auto info=m.getMoveBaseDamage(b);
        const int hit=m.calculateDamageToPlayer(b,info.damage);
        for(int j=0;j<info.attackCount;++j) {
            int absorbed=std::min(block,hit);block-=absorbed;
            int unblocked=hit-absorbed;
            if(unblocked>0 && buffer>0) --buffer; else loss+=unblocked;
        }
        other+=std::max(0,m.strength)*15+std::max(0,m.block)*10;
    }
    if(threat) *threat=loss*40+other;
    return loss;
}
Json cardKey(const CardInstance &c) {
    return Json::array({int(c.id),c.specialData,c.cost,c.costForTurn,c.upgraded,c.freeToPlayOnce,c.retain,c.forcedExhaust});
}
int resource(const BattleContext &b,bool terminal,const BattleContext &root) {
    int score=b.player.maxHp*30+b.player.gold*2;
    // Lesson Learned changes the permanent deck, not the current combat copy.
    // Count only gains since this search root, so existing upgrades get no
    // repeated reward and an equally lethal line prefers the permanent gain.
    if(b.masterDeckKnown && root.masterDeckKnown && b.masterDeck.size()==root.masterDeck.size()) {
        for(size_t i=0;i<b.masterDeck.size();++i)
            if(b.masterDeck[i].id==root.masterDeck[i].id)
                score+=120*std::max(0,b.masterDeck[i].getUpgradeCount()-root.masterDeck[i].getUpgradeCount());
    }
    available(b,[&](const CardInstance &c) {
        if(c.id==CardId::RITUAL_DAGGER) score+=c.specialData*80+(terminal?0:40);
        if(!terminal) {
            if(c.id==CardId::FEED)score+=40;
            if(c.id==CardId::LESSON_LEARNED)score+=40;
            if(c.id==CardId::CONJURE_BLADE)score+=25;
        }
    });
    for(const auto &c:b.cards.exhaustPile) if(c.id==CardId::RITUAL_DAGGER) score+=c.specialData*80;
    if(terminal) score+=b.player.curHp-root.player.curHp;
    if(terminal) {
        // Same terminal inventory values as SaveState PotionState.POTION_VALUES.
        static const std::map<Potion,int> values={
            {Potion::AMBROSIA,100},{Potion::ANCIENT_POTION,20},{Potion::ATTACK_POTION,15},
            {Potion::BLESSING_OF_THE_FORGE,20},{Potion::BLOCK_POTION,60},{Potion::BLOOD_POTION,120},
            {Potion::BOTTLED_MIRACLE,60},{Potion::COLORLESS_POTION,15},{Potion::CULTIST_POTION,30},
            {Potion::CUNNING_POTION,40},{Potion::DEXTERITY_POTION,12},{Potion::DISTILLED_CHAOS,40},
            {Potion::DUPLICATION_POTION,50},{Potion::ELIXIR_POTION,20},{Potion::ENERGY_POTION,60},
            {Potion::ENTROPIC_BREW,240},{Potion::ESSENCE_OF_DARKNESS,60},{Potion::ESSENCE_OF_STEEL,60},
            {Potion::EXPLOSIVE_POTION,40},{Potion::FAIRY_POTION,100},{Potion::FEAR_POTION,20},
            {Potion::FIRE_POTION,40},{Potion::FOCUS_POTION,60},{Potion::FRUIT_JUICE,30},
            {Potion::GAMBLERS_BREW,500},{Potion::GHOST_IN_A_JAR,80},{Potion::HEART_OF_IRON,48},
            {Potion::LIQUID_BRONZE,20},{Potion::LIQUID_MEMORIES,30},{Potion::POISON_POTION,20},
            {Potion::POTION_OF_CAPACITY,30},{Potion::POWER_POTION,50},{Potion::REGEN_POTION,64},
            {Potion::SNECKO_OIL,75},{Potion::SPEED_POTION,75},{Potion::FLEX_POTION,21},
            {Potion::STRENGTH_POTION,40},{Potion::SWIFT_POTION,40},{Potion::WEAK_POTION,50}};
        for(int i=0;i<b.potionCapacity;++i) {auto it=values.find(b.potions[i]);if(it!=values.end())score+=it->second;}
    }
    if(b.player.hasRelic<R::LIZARD_TAIL>())score+=400;
    return score;
}
}
Json TacticalScore::json() const {
    return {{"survival",survival},{"damage",damage},{"threat",threat},{"lethal",lethal},
        {"scaling",scaling},{"resource",resource},{"mechanism",mechanism},{"total",total()}};
}
TacticalScore evaluate(const BattleContext &root,const BattleContext &b) {
    TacticalScore s;
    if(b.player.curHp<=0 || b.outcome==Outcome::PLAYER_LOSS) {s.survival=-1000000;return s;}
    s.damage=(enemyHp(root)-enemyHp(b))*10;
    if(b.outcome==Outcome::PLAYER_VICTORY) {s.lethal=1000000;s.resource=resource(b,true,root);return s;}
    int threat=0;const int damage=incoming(b,&threat);s.threat=-threat;
    int danger=std::max(damage,std::max(1,b.player.maxHp/5));
    s.survival=b.player.curHp*100-200*std::max(0,2*danger-b.player.curHp)-700*std::max(0,danger-b.player.curHp);
    int enemyTotal=0,alive=0;
    for(int i=0;i<b.monsters.monsterCount;++i) {
        const auto &m=b.monsters.arr[i];
        if(m.id==MonsterId::GREMLIN_NOB || m.id==MonsterId::LAGAVULIN) s.survival/=2;
        if(!m.isTargetable())continue; ++alive;enemyTotal+=m.curHp;
        auto info=m.getMoveBaseDamage(b);if(m.curHp<=5 && info.attackCount>0 && info.damage>0)s.lethal+=150;

    }
    int attacks=0,skills=0,fuel=0,count=0,demand=0;
    available(b,[&](const auto &c){++count;attacks+=c.getType()==CardType::ATTACK;skills+=c.getType()==CardType::SKILL;fuel+=c.doesExhaust();});
    if(power(b,PS::CORRUPTION))fuel=skills;
    else if(has(b,CardId::TRUE_GRIT)||has(b,CardId::SECOND_WIND)||has(b,CardId::FIEND_FIRE)||has(b,CardId::BURNING_PACT))fuel=std::max(fuel,count-1);
    s.mechanism+=b.player.strength*std::min(8,attacks)*10;
    s.mechanism+=std::min(5,fuel)*(power(b,PS::FEEL_NO_PAIN)*10+power(b,PS::DARK_EMBRACE)*25+(power(b,PS::CORRUPTION)?25:0));
    int retained=(power(b,PS::BARRICADE)||power(b,PS::BLUR))?b.player.block:
        b.player.hasRelic<R::CALIPERS>()?std::max(0,b.player.block-15):0;
    s.mechanism+=std::min(retained,std::max(0,enemyTotal))*10;
    auto character=sts::search::characterMechanisms(b);
    s.mechanism+=character.total();s.mechanismRules=character.rules;
    double orbDamage=0,orbBlock=0,energy=0;
    for(int i=0;i<b.player.orbSlots;++i) {
        const auto o=b.player.orbTypes[i];
        if(o==Orb::LIGHTNING)orbDamage+=std::max(0,3+b.player.focus)*1.5*(power(b,PS::ELECTRO)?alive:1);
        if(o==Orb::FROST)orbBlock+=std::max(0,2+b.player.focus)*1.5;
        if(o==Orb::PLASMA)energy+=1.5;
        if(o==Orb::DARK && i==0 && (has(b,CardId::DUALCAST)||has(b,CardId::MULTI_CAST)||has(b,CardId::RECURSION)))orbDamage+=b.player.orbData[i]*0.5;
    }
    for(int i=0;i<b.cards.cardsInHand;++i) {const auto &c=b.cards.hand[i];demand+=std::max(0,int(c.costForTurn));
        if(c.id==CardId::MIRACLE)s.resource+=20;
        if(c.id==CardId::CATALYST)s.resource+=25;

    }
    s.mechanism+=int(std::min(double(enemyTotal),orbDamage)*10)+int(std::min(orbBlock,double(damage))*15)+int(std::min(energy,double(std::max(0,demand-b.player.energy)))*20);
    s.mechanism+=std::max(0,power(b,PS::ECHO_FORM))*std::min(4,count)*15;

    s.mechanism=std::clamp(s.mechanism,-20000,20000);
    s.scaling=b.player.dexterity*3+power(b,PS::DEMON_FORM)*6+power(b,PS::FIRE_BREATHING)*2+power(b,PS::COMBUST)*2+power(b,PS::EVOLVE)*16;
    s.resource+=resource(b,false,root);return s;
}
int priority(const BattleContext &b,const SA &a) {
    if(a.getActionType()==AT::END_TURN || a.getActionType()==AT::POTION)return -50000;
    if(a.getActionType()==AT::SINGLE_CARD_SELECT && isCharacterSelection(b.cardSelectInfo.cardSelectTask)) {
        if(a.getSelectIdx()==CHARACTER_SELECT_CONFIRM)return 0;
        return sts::search::characterSelectionPriority(b,b.cardSelectInfo.options.at(a.getSelectIdx()),
            sts::search::selectionPurpose(b.cardSelectInfo.cardSelectTask))*1000;
    }
    if(a.getActionType()!=AT::CARD)return 0;
    const auto &c=b.cards.hand[a.getSourceIdx()];int p=0;
    const auto *m=c.requiresTarget()?&b.monsters.arr[a.getTargetIdx()]:nullptr;
    switch(c.id) {
    case CardId::CORRUPTION:case CardId::DARK_EMBRACE:case CardId::FEEL_NO_PAIN:p=90;break;
    case CardId::AFTER_IMAGE:case CardId::ACCURACY:case CardId::FOOTWORK:
    case CardId::DEFRAGMENT:case CardId::ELECTRODYNAMICS:case CardId::ECHO_FORM:case CardId::LOOP:p=80;break;
    case CardId::BODY_SLAM:p=b.player.block>0?10:-60;break;
    case CardId::ENTRENCH:p=b.player.block>0?60:-100;break;
    case CardId::DROPKICK:p=m && m->vulnerable>0?100:-10;break;
    default:break;
    }
    const auto color=getCardColor(c.id);
    if(color==CardColor::GREEN || color==CardColor::PURPLE ||
       (color!=CardColor::RED && color!=CardColor::BLUE && (b.player.cc==CharacterClass::SILENT || b.player.cc==CharacterClass::WATCHER)))
        return sts::search::characterPlayPriority(b,c,c.requiresTarget()?a.getTargetIdx():-1)*1000-sts::search::characterFallbackRank(b,c.id);
    if(c.getType()==CardType::POWER && p==0)p=20;
    if(c.costForTurn==0 && getBaseDamage(c.id,c.upgraded)>0)p+=5;
    // Mechanism priority dominates the stable legacy fallback order.
    return p*1000-sts::search::Expert::getPlayOrdering(c.id);
}
Json stateKey(const BattleContext &b,const std::array<int,5> *sourceOrder) {
    if(b.inputState!=InputState::PLAYER_NORMAL || b.actionQueue.size || b.cardQueue.size)return nullptr;
    const auto &p=b.player;
    const bool logical=b.headlessRngKnown && sourceOrder;
    Json out=Json::array();
    auto misc=b.miscBits;
    if (!p.hasStatus<PS::STORM>() || !p.hasStatus<PS::HEX>()) misc.reset(BattleContext::STORM_BEFORE_HEX);
    if (!p.hasStatus<PS::MAGNETISM>() || !p.hasStatus<PS::HELLO_WORLD>()) misc.reset(BattleContext::MAGNETISM_BEFORE_HELLO);
    if (!p.hasStatus<PS::HELLO_WORLD>() || !p.hasStatus<PS::CREATIVE_AI>()) misc.reset(BattleContext::HELLO_BEFORE_CREATIVE);
    if (!p.hasStatus<PS::MAGNETISM>() || !p.hasStatus<PS::CREATIVE_AI>()) misc.reset(BattleContext::MAGNETISM_BEFORE_CREATIVE);
    if (!p.hasStatus<PS::WRAITH_FORM>() || !p.hasStatus<PS::LOSE_STRENGTH>()) misc.reset(BattleContext::WRAITH_BEFORE_FLEX);
    if (!p.hasStatus<PS::WRAITH_FORM>() || !p.hasStatus<PS::WELL_LAID_PLANS>()) misc.reset(BattleContext::WRAITH_BEFORE_RETAIN);
    const int bombs[]{p.bomb1,p.bomb2,p.bomb3};
    for (int i=0;i<3;++i) if (!bombs[i] || !p.hasStatus<PS::WELL_LAID_PLANS>()) misc.reset(BattleContext::BOMB_AFTER_RETAIN_1+i);
    out.push_back(Json::array({b.seed,b.floorNum,int(b.encounter),b.ascension,int(b.outcome),b.turn,
        b.isBattleOver,b.endTurnQueued,b.turnHasEnded,b.skipMonsterTurn,6,b.potionCount,b.potionCapacity,b.powersPlayedThisCombat,b.mantraGained,int(b.lastCardType),misc.to_ullong()}));
    out.push_back(Json::array({b.masterDeckKnown,b.cardRngKnown,b.cardRng.counter,b.cardRng.seed0,b.cardRng.seed1}));
    out.push_back(cardKey(b.headlessRngKnown && !p.hasStatus<PS::NIGHTMARE>() ? CardInstance{} : b.nightmareCard));
    Json master=Json::array();for(const auto &card:b.masterDeck)master.push_back(cardKey(card));out.push_back(master);
    out.push_back(Json::array({int(p.cc),p.gold,p.curHp,p.maxHp,p.energy,p.energyPerTurn,p.cardDrawPerTurn,int(p.stance),p.orbSlots,
        p.block,p.artifact,p.dexterity,p.focus,p.strength,p.justAppliedBits,p.statusBits0,p.statusBits1,
        p.relicBits0,p.relicBits1,p.relicBits2,p.happyFlowerCounter,p.incenseBurnerCounter,p.inkBottleCounter,p.inserterCounter,p.nunchakuCounter,p.penNibCounter,p.sundialCounter,
        p.haveUsedNecronomiconThisTurn,p.combustHpLoss,p.devaFormEnergyPerTurn,p.echoFormCardsDoubled,p.panacheCounter,p.bomb1,p.bomb2,p.bomb3,
        p.cardsPlayedThisTurn,p.attacksPlayedThisTurn,p.skillsPlayedThisTurn,p.orangePelletsCardTypesPlayed.to_ulong(),p.cardsDiscardedThisTurn,b.headlessRngKnown?p.omamoriCounter:0,p.timesDamagedThisCombat,p.lastDamageTaken,p.lightningChanneled,p.frostChanneled,p.hasStatus<PS::SURROUNDED>()?p.lastTargetedMonster:0}));
    if(logical && p.hasStatus<PS::SURROUNDED>() && p.lastTargetedMonster>=0 && p.lastTargetedMonster<5)out.back().back()=sourceOrder->at(p.lastTargetedMonster);
    // These powers are represented solely by status bits in Player::buff().
    // The Java importer also writes their sentinel -1 amount into statusMap.
    for(const auto &[k,v]:p.statusMap) {
        if(b.headlessRngKnown && !p.hasStatusRuntime(k))continue;
        if(b.headlessRngKnown && (k==PS::BARRICADE || k==PS::CORRUPTION || k==PS::CONFUSED || k==PS::HEX || k==PS::PEN_NIB || k==PS::SURROUNDED || k==PS::ELECTRO || k==PS::NO_DRAW || k==PS::WRATH_NEXT_TURN))continue;
        out.push_back(Json::array({int(k),v}));
    }
    for(int i=0;i<p.orbSlots;++i)out.push_back(Json::array({int(p.orbTypes[i]),p.orbData[i]}));
    for(const auto &r:{b.aiRng,b.cardRandomRng,b.miscRng,b.monsterHpRng,b.potionRng,b.shuffleRng})out.push_back(Json::array({r.counter,r.seed0,r.seed1}));
    if(b.headlessRngKnown)out.push_back(Json::array({"headless",b.headlessRng.counter,b.headlessRng.seed0,b.headlessRng.seed1}));
    for(int i=0;i<b.potionCapacity;++i)out.push_back(int(b.potions[i]));
    const auto rosterOffset=out.size();
    out.push_back(Json::array({b.monsters.monsterCount,b.monsters.monstersAlive,b.monsters.extraRollMoveOnTurn.to_ulong(),b.monsters.skipTurn.to_ulong()}));
    std::vector<std::pair<int,Json>> ordered;
    for(int i=0;i<b.monsters.monsterCount;++i) {
        const auto &m=b.monsters.arr[i];
        if(logical && (m.id==MonsterId::INVALID || (m.curHp<=0 && !m.halfDead) || m.isEscapingB))continue;
        const int unique0=(m.id==MonsterId::GREEN_LOUSE || m.id==MonsterId::RED_LOUSE) && !m.hasStatus<MS::CURL_UP>()?0:m.uniquePower0;
        Json monster=Json::array({int(m.id),m.idx,m.curHp,m.maxHp,m.block,m.isEscapingB,m.halfDead,m.escapeNext,int(m.moveHistory[0]),int(m.moveHistory[1]),m.statusBits,m.artifact,m.blockReturn,m.choked,m.corpseExplosion,m.lockOn,m.mark,m.metallicize,m.platedArmor,m.poison,m.regen,m.shackled,m.strength,m.vulnerable,m.weak,unique0,m.uniquePower1,m.miscInfo});
        // These two bosses branch only on the current move; original queued
        // SetMove/ChangeState can duplicate it in history without a new turn.
        if(b.headlessRngKnown && (m.id==MonsterId::SLIME_BOSS || m.id==MonsterId::THE_GUARDIAN))monster[9]=0;
        if(b.headlessRngKnown && (m.moveHistory[0]==MMID::ACID_SLIME_L_SPLIT || m.moveHistory[0]==MMID::SPIKE_SLIME_L_SPLIT))monster[9]=0;
        if(b.headlessRngKnown && m.id==MonsterId::HEXAGHOST && m.moveHistory[0]!=MMID::HEXAGHOST_DIVIDER)monster[27]=0;
        if(b.headlessRngKnown && m.id==MonsterId::HEXAGHOST)monster[9]=0; // Its cycle is stored in active_orbs, not history.
        // Java's death animation clears powers asynchronously. Dead, non-reviving
        // slots are unselectable; all on-death actions have already drained here.
        // Half-dead Darklings/Awakened One retain their complete power state.
        if(b.headlessRngKnown && m.curHp<=0 && !m.halfDead) for(int field=10;field<=26;++field)monster[field]=0;
        if(logical) {
            const int external=sourceOrder->at(i);
            if(external<0)throw Unsupported("unmapped_live_monster_in_parity_key");
            monster[1]=external;
            monster.push_back(b.monsters.extraRollMoveOnTurn.test(i));monster.push_back(b.monsters.skipTurn.test(i));
            ordered.emplace_back(external,std::move(monster));
        } else out.push_back(std::move(monster));
    }
    if(logical) {
        // Compare full live actors by real source target slot. Dead summoning
        // parents live in MonsterRoster's checked public ledger, not recyclable
        // C++ combat storage. Internal search dedup still uses physical slots.
        out[rosterOffset]=Json::array({"logical-source-targets-v1",ordered.size(),b.monsters.monstersAlive});
        std::sort(ordered.begin(),ordered.end(),[](const auto &a,const auto &b){return a.first<b.first;});
        for(auto &entry:ordered)out.push_back(std::move(entry.second));
    }
    Json hand=Json::array();for(int i=0;i<b.cards.cardsInHand;++i)hand.push_back(cardKey(b.cards.hand[i]));out.push_back(hand);
    for(const auto *pile:{&b.cards.drawPile,&b.cards.discardPile,&b.cards.exhaustPile}) {Json a=Json::array();for(const auto &c:*pile)a.push_back(cardKey(c));out.push_back(a);}
    for(const auto &c:b.cards.stasisCards)out.push_back(cardKey(c));
    out.push_back(Json::array({b.cards.handNormalityCount,b.cards.handPainCount,b.cards.strikeCount,b.cards.handBloodCardCount,b.cards.drawPileBloodCardCount,b.cards.discardPileBloodCardCount}));
    return out;
}
TurnSearchResult turnSearch(const BattleContext &root,int cap,long timeout,const std::string &profile,bool newTurnDedup,
                            const std::function<bool()> &memoryLimitReached) {
    sts::search::ActionEnumerationOptions options;options.allowPotions=true;options.allowRootPotions=true;
    std::vector<SA> rootActions;sts::search::enumerateActions(root,options,true,rootActions);
    if(rootActions.size()==1) {
        TurnSearchResult forced;forced.path=rootActions;forced.reason="FORCED_ROOT_ACTION";return forced;
    }
    TurnSearchResult result;
    auto memoryReached=[&]{
        if(!result.memoryLimitHit && memoryLimitReached)result.memoryLimitHit=memoryLimitReached();
        return result.memoryLimitHit;
    };
    auto finishMemoryStop=[&]{
        result.reason="MEMORY_LIMIT";
        std::optional<SA> fallback;
        int score=0;
        for(const auto &a:rootActions) {
            if(!a.isValidAction(root))continue;
            const int rank=priority(root,a);
            if(!fallback || rank>score){fallback=a;score=rank;}
        }
        if(fallback)result.path.push_back(*fallback);
    };
    if(memoryReached()){finishMemoryStop();return result;}

    struct Candidate {PathId path;int score;int turn;};
    struct Pending {
        std::unique_ptr<BattleContext> state;
        Candidate candidate;
    };
    std::vector<PathLink> paths{{0,{}}};
    std::vector<Pending> turns;
    // Path IDs increase in the same order as the old queue's insertion tie-break.
    auto less=[](const Pending &a,const Pending &b){
        const auto &x=a.candidate,&y=b.candidate;
        return x.score==y.score?x.path>y.path:x.score<y.score;
    };
    auto pushTurn=[&](Pending n){turns.push_back(std::move(n));std::push_heap(turns.begin(),turns.end(),less);};
    pushTurn({std::make_unique<BattleContext>(root),{0,evaluate(root,root).total(),root.turn}});
    std::optional<Candidate> best,win,death,progress;
    SeenStates seen;
    auto rootKey=stateKey(root);if(!rootKey.is_null())seen.insert(Json::to_msgpack(rootKey));
    auto deadline=timeout==0?std::chrono::steady_clock::time_point::max():
        std::chrono::steady_clock::now()+std::chrono::milliseconds(timeout);
    while(!result.memoryLimitHit && !turns.empty() && result.expansions<cap && std::chrono::steady_clock::now()<deadline) {
        std::pop_heap(turns.begin(),turns.end(),less);
        auto turn=turns.back().candidate;
        std::vector<Pending> stack;
        stack.push_back(std::move(turns.back()));turns.pop_back();
        while(!result.memoryLimitHit && !stack.empty() && result.expansions<cap && std::chrono::steady_clock::now()<deadline) {
            auto pending=std::move(stack.back());stack.pop_back();
            const auto n=pending.candidate;
            const auto &state=*pending.state;
            if(state.outcome==Outcome::PLAYER_LOSS || state.player.curHp<=0) {if(!death || n.turn>death->turn)death=n;continue;}
            if(state.outcome==Outcome::PLAYER_VICTORY) {if(!win || n.score>win->score)win=n;continue;}
            if(n.path!=0 && (!progress || n.score>progress->score))progress=n;
            if(n.path!=turn.path && n.turn>turn.turn) {
                if(!best || n.score>best->score)best=n;
                if(turns.size()==turns.capacity() && memoryReached())break;
                pushTurn(std::move(pending));continue;
            }
            std::vector<SA> actions;sts::search::enumerateActions(state,options,n.path==0,actions);
            std::vector<std::pair<int,SA>> ranked;ranked.reserve(actions.size());
            for(const auto &a:actions)ranked.emplace_back(priority(state,a),a);
            std::stable_sort(ranked.begin(),ranked.end(),[](const auto &a,const auto &b){return a.first>b.first;});
            for(std::size_t i=0;i<actions.size();++i)actions[i]=ranked[i].second;
            auto oldSize=stack.size();
            for(auto it=actions.begin();it!=actions.end();++it) {
                if(result.expansions>=cap || std::chrono::steady_clock::now()>=deadline)break;
                if(result.expansions!=0 && (result.expansions%64)==0 && memoryReached())break;
                auto child=std::make_unique<BattleContext>(state);
                try {ExecutionBudget budget(deadline);it->execute(*child);}
                catch(const ExecutionTimeout &) {break;}
                ++result.expansions;
                if(child->undefinedBehaviorEvoked)throw Unsupported("engine_undefined_behavior");
                if(!newTurnDedup || child->turn>n.turn) {
                    const auto begin=std::chrono::steady_clock::now();
                    auto key=stateKey(*child);
                    ++result.dedupChecks;
                    if(!key.is_null() && seen.size()+1>seen.bucket_count()*seen.max_load_factor() && memoryReached())break;
                    const bool duplicate=!key.is_null() && !seen.insert(Json::to_msgpack(key)).second;
                    result.dedupNanos+=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-begin).count();
                    if(duplicate){++result.duplicates;continue;}
                }
                if((paths.size()==paths.capacity() || stack.size()==stack.capacity()) && memoryReached())break;
                const Candidate candidate{static_cast<PathId>(paths.size()),evaluate(root,*child).total(),child->turn};
                paths.push_back({n.path,*it});
                if(child->outcome==Outcome::PLAYER_VICTORY && child->player.curHp>0) {if(!win || candidate.score>win->score)win=candidate;}
                else if(child->outcome==Outcome::PLAYER_LOSS || child->player.curHp<=0) {if(!death || candidate.turn>death->turn)death=candidate;}
                else if(!progress || candidate.score>progress->score)progress=candidate;
                stack.push_back({std::move(child),candidate});
            }
            std::reverse(stack.begin()+oldSize,stack.end());
        }
        if(win && profile!="DEEP")break;
        if(profile=="FAST" && best && result.expansions>=std::max(1,cap/3))break;
    }
    bool allLose=!result.memoryLimitHit && !win && death && turns.empty() && result.expansions<cap && std::chrono::steady_clock::now()<deadline;
    const auto chosen=win?win:allLose?death:best?best:progress?progress:death;
    result.victory=bool(win);result.reason=win?"VICTORY":result.memoryLimitHit?"MEMORY_LIMIT":allLose?"ALL_LOSE":
        result.expansions>=cap?"EXPANSION_LIMIT":std::chrono::steady_clock::now()>=deadline?"TIMEOUT":"SEARCH_EXHAUSTED";
    if(!chosen && result.memoryLimitHit){finishMemoryStop();return result;}
    if(chosen)for(auto id=chosen->path;id!=0;id=paths[id].parent)result.path.push_back(paths[id].action);
    std::reverse(result.path.begin(),result.path.end());return result;
}

int layeredPriority(const BattleContext &b,const SA &a) {
    const int base=priority(b,a);
    if(a.getActionType()!=AT::CARD)return base;
    const auto &c=b.cards.hand[a.getSourceIdx()];
    auto handHas=[&](CardId id) {
        for(int i=0;i<b.cards.cardsInHand;++i)if(b.cards.hand[i].id==id)return true;
        return false;
    };
    auto rank=[&](int p){return p*1000-sts::search::Expert::getPlayOrdering(c.id);};
    switch(c.id) {
    case CardId::CORRUPTION:case CardId::DARK_EMBRACE:case CardId::FEEL_NO_PAIN: {
        bool fuel=false,skill=false;
        available(b,[&](const CardInstance &card){
            skill|=card.getType()==CardType::SKILL;
            fuel|=card.doesExhaust();
        });
        fuel|=(power(b,PS::CORRUPTION)>0 && skill) || has(b,CardId::TRUE_GRIT) ||
              has(b,CardId::SECOND_WIND) || has(b,CardId::FIEND_FIRE) || has(b,CardId::BURNING_PACT);
        return rank(fuel || (c.id==CardId::CORRUPTION && skill)?90:-60);
    }
    case CardId::SPOT_WEAKNESS: {
        if(!c.requiresTarget())return base;
        const auto move=b.monsters.arr[a.getTargetIdx()].getMoveBaseDamage(b);
        return rank(move.attackCount>0 && move.damage>0?70:-100);
    }
    case CardId::DUALCAST:case CardId::RECURSION:case CardId::MULTI_CAST: {
        if(b.player.orbSlots<=0)return rank(-100);
        switch(b.player.orbTypes[0]) {
        case Orb::FROST:return rank(incoming(b)>0?65:-30);
        case Orb::DARK:return rank(b.player.orbData[0]>=enemyHp(b)?100:20);
        case Orb::LIGHTNING:case Orb::PLASMA:return rank(35);
        default:return rank(-100);
        }
    }
    case CardId::TURBO: {
        int demand=0;
        for(int i=0;i<b.cards.cardsInHand;++i)
            if(b.cards.hand[i].id!=CardId::TURBO)demand+=std::max(0,int(b.cards.hand[i].costForTurn));
        return rank(demand>b.player.energy?70:-90);
    }
    case CardId::DEFEND_RED:case CardId::DEFEND_GREEN:case CardId::DEFEND_BLUE:case CardId::DEFEND_PURPLE:
    case CardId::ARMAMENTS:case CardId::IRON_WAVE:case CardId::SHRUG_IT_OFF:case CardId::TRUE_GRIT:
    case CardId::POWER_THROUGH:case CardId::FLAME_BARRIER:case CardId::IMPERVIOUS:
        return handHas(CardId::BODY_SLAM)?std::max(base,rank(40)):base;
    default:return base;
    }
}
TurnSearchResult layeredTurnSearch(const BattleContext &root,int cap,long timeout,bool tacticalOrdering,
                                   const std::function<bool()> &memoryLimitReached) {
    using Clock=std::chrono::steady_clock;
    using namespace std::chrono;
    const auto started=Clock::now();
    const auto deadline=started+milliseconds(timeout);
    constexpr std::array<int,4> horizons{1,2,4,6};
    constexpr int maxTurns=horizons.back();
    sts::search::ActionEnumerationOptions options;options.allowPotions=true;options.allowRootPotions=true;
    struct Candidate {PathId path;int first,score,level,turn;};
    struct Cursor {
        std::unique_ptr<BattleContext> state;
        PathId path;
        std::vector<SA> actions;
        std::size_t next=0;
    };
    struct Branch {int first,level;std::vector<Cursor> stack;};
    struct Boundary {Candidate candidate;std::weak_ptr<Branch> branch;};
    auto actionsFor=[&](std::unique_ptr<BattleContext> state,PathId path){
        Cursor c{std::move(state),path,{},0};
        const auto &b=c.state?*c.state:root;
        sts::search::enumerateActions(b,options,path==0,c.actions);
        std::vector<std::pair<int,SA>> ranked;ranked.reserve(c.actions.size());
        for(const auto &a:c.actions)
            ranked.emplace_back(tacticalOrdering?layeredPriority(b,a):priority(b,a),a);
        std::stable_sort(ranked.begin(),ranked.end(),[](const auto &a,const auto &b){return a.first>b.first;});
        for(std::size_t i=0;i<ranked.size();++i)c.actions[i]=ranked[i].second;
        return c;
    };
    TurnSearchResult result;
    auto roots=actionsFor(nullptr,0);
    if(roots.actions.size()==1) {
        result.path=roots.actions;result.reason="FORCED_ROOT_ACTION";
        result.searchMicros=duration_cast<microseconds>(Clock::now()-started).count();
        return result;
    }
    auto memoryReached=[&]{
        if(!result.memoryLimitHit && memoryLimitReached)result.memoryLimitHit=memoryLimitReached();
        return result.memoryLimitHit;
    };
    memoryReached();
    std::vector<PathLink> paths{{0,{}}};
    std::array<std::deque<std::shared_ptr<Branch>>,maxTurns> work;
    std::array<std::vector<Boundary>,maxTurns+1> boundary;
    // Include the first action in deduplication: equivalent states reached from
    // different root actions still supply evidence for comparing those actions.
    // Keep the full keys after pruning; a discarded branch is still visited.
    std::vector<SeenStates> seen(roots.actions.size());
    std::optional<Candidate> win,death,progress;
    int winHp=0;
    std::vector<int> counts(roots.actions.size());
    auto enqueue=[&](const Candidate &n,std::unique_ptr<BattleContext> state) {
        auto branch=std::make_shared<Branch>();
        branch->first=n.first;branch->level=n.level;
        branch->stack.push_back(actionsFor(std::move(state),n.path));
        work[n.level].push_back(branch);
        return branch;
    };
    auto prune=[](const Boundary &entry) {
        // Leave an empty queue entry until its normal turn; free the heavy frontier now.
        if(auto branch=entry.branch.lock())branch->stack.clear();
    };
    auto admit=[&](const Candidate &n,std::unique_ptr<BattleContext> state) {
        auto &pool=boundary[n.level];
        pool.push_back({n,{}});
        std::stable_sort(pool.begin(),pool.end(),[](const Boundary &a,const Boundary &b){
            return a.candidate.score>b.candidate.score;
        });
        std::fill(counts.begin(),counts.end(),0);
        auto it=std::remove_if(pool.begin(),pool.end(),[&](const Boundary &p){
            if(++counts[p.candidate.first]<=2)return false;
            prune(p);return true;
        });
        pool.erase(it,pool.end());
        while(pool.size()>8){prune(pool.back());pool.pop_back();}
        if(n.level<maxTurns) {
            auto entry=std::find_if(pool.begin(),pool.end(),[&](const Boundary &p){return p.candidate.path==n.path;});
            if(entry!=pool.end())entry->branch=enqueue(n,std::move(state));
        }
    };
    auto advance=[&](Cursor &c,int rootIndex,Clock::time_point until,Branch *branch) {
        if((result.expansions%64)==0 && memoryReached())return false;
        const auto parent=c.path;
        const auto action=c.actions[c.next];
        auto child=std::make_unique<BattleContext>(c.state?*c.state:root);
        try {ExecutionBudget budget(until);action.execute(*child);}
        catch(const ExecutionTimeout &) {return false;}
        ++c.next;++result.expansions;
        if(child->undefinedBehaviorEvoked)throw Unsupported("engine_undefined_behavior");
        // The path table owns the action history, so an exhausted cursor no
        // longer needs to keep its battle state alive for a child to use.
        if(branch && c.next==c.actions.size())branch->stack.pop_back();
        const bool loss=child->outcome==Outcome::PLAYER_LOSS || child->player.curHp<=0;
        const bool victory=!loss && child->outcome==Outcome::PLAYER_VICTORY;
        bool stable=false;
        if(!loss && !victory) {
            const auto begin=Clock::now();
            auto key=stateKey(*child);
            stable=!key.is_null();
            ++result.dedupChecks;
            auto &visited=seen[rootIndex];
            if(stable && visited.size()+1>visited.bucket_count()*visited.max_load_factor() && memoryReached())return false;
            const bool duplicate=stable && !visited.insert(Json::to_msgpack(key)).second;
            result.dedupNanos+=duration_cast<nanoseconds>(Clock::now()-begin).count();
            if(duplicate){++result.duplicates;return true;}
        }
        if(paths.size()==paths.capacity() && memoryReached())return false;
        const Candidate n{static_cast<PathId>(paths.size()),rootIndex,evaluate(root,*child).total(),
                          std::clamp(child->turn-root.turn,0,maxTurns),child->turn};
        paths.push_back({parent,action});
        if(loss) {
            if(!death || n.turn>death->turn)death=n;
        } else if(victory) {
            if(!win || child->player.curHp>winHp || (child->player.curHp==winHp && n.score>win->score)) {
                win=n;winHp=child->player.curHp;
            }
        } else {
            if(!progress || n.score>progress->score)progress=n;
            if(n.level>(branch?branch->level:0) && stable) {
                result.maxCompletedTurns=std::max(result.maxCompletedTurns,n.level);
                admit(n,std::move(child));
            } else if(n.level<maxTurns) {
                if(branch)branch->stack.push_back(actionsFor(std::move(child),n.path));
                else enqueue(n,std::move(child));
            }
        }
        return true;
    };
    for(int stage=0;!result.memoryLimitHit && stage<int(horizons.size());++stage) {
        const auto until=started+(deadline-started)*(stage+1)/int(horizons.size());
        const int ceiling=(cap*(stage+1)+int(horizons.size())-1)/int(horizons.size());
        while(result.expansions<ceiling && Clock::now()<until) {
            if(roots.next<roots.actions.size()) {
                if(!advance(roots,int(roots.next),until,nullptr))break;
                continue;
            }
            int level=horizons[stage]-1;
            while(level>=0 && work[level].empty())--level;
            if(level<0)break;
            auto &queue=work[level];
            auto branch=std::move(queue.front());queue.pop_front();
            while(!branch->stack.empty() && branch->stack.back().next==branch->stack.back().actions.size())
                branch->stack.pop_back();
            if(branch->stack.empty())continue;
            const bool advanced=advance(branch->stack.back(),branch->first,until,branch.get());
            if(advanced) {
                if(!branch->stack.empty())queue.push_back(std::move(branch));
            } else {
                if(!result.memoryLimitHit)queue.push_front(std::move(branch));
                break;
            }
        }
    }
    std::optional<Candidate> best;
    for(int level=maxTurns;level>0;--level) {
        const auto &pool=boundary[level];
        if(pool.empty())continue;
        if(!best)best=pool.front().candidate;
        if(std::any_of(pool.begin(),pool.end(),[&](const Boundary &n){return n.candidate.first!=pool.front().candidate.first;})) {
            best=pool.front().candidate;break;
        }
    }
    const auto chosen=win?win:best?best:progress?progress:death;
    result.victory=bool(win);
    result.reason=win?"VICTORY":result.memoryLimitHit?"MEMORY_LIMIT":result.expansions>=cap?"EXPANSION_LIMIT":
        Clock::now()>=deadline?"TIMEOUT":result.maxCompletedTurns==maxTurns?"TURN_HORIZON":"SEARCH_EXHAUSTED";
    if(chosen) {
        result.selectedCompletedTurns=chosen->level;
        for(auto id=chosen->path;id!=0;id=paths[id].parent)result.path.push_back(paths[id].action);
    } else if(result.memoryLimitHit) {
        auto action=std::find_if(roots.actions.begin(),roots.actions.end(),[&](const SA &a){return a.isValidAction(root);});
        if(action!=roots.actions.end())result.path.push_back(*action);
    }
    result.maxCompletedTurns=std::max(result.maxCompletedTurns,result.selectedCompletedTurns);
    std::reverse(result.path.begin(),result.path.end());
    result.searchMicros=duration_cast<microseconds>(Clock::now()-started).count();
    return result;
}
}
