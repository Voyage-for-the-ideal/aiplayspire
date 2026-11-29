#include "TurnSearch.h"
#include <fstream>
#include <iostream>

bool winsWith(const sts::BattleContext &root,const bridge::TurnSearchResult &result) {
    if(!result.victory || result.path.empty())return false;
    auto state=root;
    for(const auto &action:result.path) {
        if(!action.isValidAction(state))return false;
        action.execute(state);
    }
    return state.outcome==sts::Outcome::PLAYER_VICTORY;
}

bool check(sts::BattleContext root,bool layered) {
    auto search=[&](const std::function<bool()> &probe){
        return layered?bridge::layeredTurnSearch(root,200,10000,true,probe):
            bridge::turnSearch(root,200,0,"DEEP",false,probe);
    };
    const auto early=search([]{return true;});
    if(!early.memoryLimitHit || early.expansions || early.reason!="MEMORY_LIMIT" ||
        early.path.size()!=1 || !early.path.front().isValidAction(root)) {
        std::cerr<<"Invalid early memory stop\n";
        return false;
    }

    // One damaging card now wins. Find a probe position after that win where
    // the DEEP search would otherwise continue expanding siblings.
    root.monsters.monsterCount=1;
    root.monsters.monstersAlive=1;
    root.monsters.arr[0].curHp=1;
    root.monsters.arr[0].block=0;
    if(!winsWith(root,search({})))return false;
    for(int cutoff=2;cutoff<=32;++cutoff) {
        int polls=0;
        const auto bounded=search([&]{return ++polls==cutoff;});
        if(bounded.memoryLimitHit && bounded.victory && bounded.reason=="VICTORY" &&
            winsWith(root,bounded))return true;
    }
    std::cerr<<"Expected a winning path to survive memory cutoff\n";
    return false;
}

int main(int argc,char **argv) {
    if(argc!=2)return 1;
    std::ifstream input(argv[1]);
    auto root=bridge::importSnapshot(bridge::Json::parse(input)).battle;
    for(bool layered:{false,true})if(!check(root,layered)) {
        std::cerr<<(layered?"layered-v1":"legacy")<<" memory regression failed\n";
        return 1;
    }
    return 0;
}
