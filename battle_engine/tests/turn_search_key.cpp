#include "TurnSearch.h"
#include "sim/search/ActionEnumerator.h"
#include <fstream>
#include <iostream>
#include <limits>

namespace {
bool same(const sts::BattleContext &b) {
    auto key=bridge::stateKey(b);
    auto bytes=bridge::packedStateKey(b);
    if(key.is_null())return bytes.empty();
    return bytes==bridge::Json::to_msgpack(key);
}
bool check(const sts::BattleContext &root) {
    if(!same(root))return false;
    auto numbers=root;
    numbers.headlessRngKnown=true;
    numbers.aiRng.seed0=std::numeric_limits<std::uint64_t>::max();
    numbers.aiRng.seed1=65536;
    numbers.headlessRng.seed0=4294967296ULL;
    numbers.player.gold=128;
    numbers.player.dexterity=-129;
    numbers.player.strength=-33;
    if(!same(numbers))return false;
    auto artOfWar=numbers;
    artOfWar.player.setHasRelic<sts::RelicId::ART_OF_WAR>(true);
    if(!same(artOfWar))return false;
    const auto artKey=bridge::packedStateKey(artOfWar);
    artOfWar.player.artOfWarGainEnergyNext=!artOfWar.player.artOfWarGainEnergyNext;
    if(!same(artOfWar) || artKey==bridge::packedStateKey(artOfWar))return false;
    artOfWar.player.artOfWarGainEnergyNext=!artOfWar.player.artOfWarGainEnergyNext;
    artOfWar.player.artOfWarFirstTurn=!artOfWar.player.artOfWarFirstTurn;
    if(!same(artOfWar) || artKey==bridge::packedStateKey(artOfWar))return false;
    auto inFlight=root;
    inFlight.actionQueue.size=1;
    if(!bridge::packedStateKey(inFlight).empty() || !same(inFlight))return false;
    auto dead=root;
    dead.headlessRngKnown=true;
    dead.monsters.arr[0].curHp=0;
    if(!same(dead))return false;

    // Exercise every stable root action, plus several consecutive descendants
    // from the production planner, including changes to turn/RNG and piles.
    sts::search::ActionEnumerationOptions options;
    options.allowPotions=true;
    options.allowRootPotions=true;
    std::vector<sts::search::Action> actions;
    if(bridge::stateKey(root).is_null())return true;
    sts::search::enumerateActions(root,options,true,actions);
    for(const auto &action:actions) {
        auto child=root;
        action.execute(child);
        if(!child.undefinedBehaviorEvoked && !same(child))return false;
    }
    const auto result=bridge::layeredTurnSearch(root,150,60000);
    auto child=root;
    for(const auto &action:result.path) {
        if(!action.isValidAction(child))return false;
        action.execute(child);
        if(!same(child))return false;
    }
    return true;
}
}

int main(int argc,char **argv) {
    if(argc<2)return 1;
    for(int i=1;i<argc;++i) {
        std::ifstream input(argv[i]);
        auto snapshot=bridge::Json::parse(input);
        auto root=bridge::importSnapshot(snapshot).battle;
        if(!check(root)) {
            std::cerr<<"State key bytes differ at "<<argv[i]<<'\n';
            return 1;
        }
    }
    return 0;
}
