#include "Snapshot.h"
#include <iostream>
#include <sstream>
#ifdef _WIN32
#include <windows.h>
#endif
#ifdef __linux__
#include <cerrno>
#include <charconv>
#include <fcntl.h>
#include <fstream>
#include <unistd.h>
#ifdef __GLIBC__
#include <malloc.h>
#endif
namespace {
class LaneMemory {
    int fd=-1;
    bool firstProbe=true;
    std::uint64_t current() {
        if(fd<0) {
            std::ifstream groups("/proc/self/cgroup");
            std::string line;
            while(std::getline(groups,line))if(line.compare(0,4,"0::/")==0) {
                fd=open(("/sys/fs/cgroup"+line.substr(3)+"/memory.current").c_str(),O_RDONLY|O_CLOEXEC);
                break;
            }
            if(fd<0)throw bridge::Unsupported("lane_memory_guard_unavailable");
        }
        char buf[32];
        ssize_t size;
        do {size=pread(fd,buf,sizeof(buf),0);} while(size<0 && errno==EINTR);
        std::uint64_t bytes=0;
        if(size<=1 || buf[size-1]!='\n')throw bridge::Unsupported("lane_memory_guard_read_failed");
        const auto end=buf+size-1;
        const auto parsed=std::from_chars(buf,end,bytes);
        if(parsed.ec!=std::errc{} || parsed.ptr!=end)throw bridge::Unsupported("lane_memory_guard_read_failed");
        return bytes;
    }
public:
    ~LaneMemory(){if(fd>=0)close(fd);}
    void startRequest(){firstProbe=true;}
    bool reached(std::uint64_t limit) {
        auto bytes=current();
#ifdef __GLIBC__
        constexpr std::uint64_t headroom=128ULL*1024*1024;
        // Previous search storage has been destroyed, but its allocator pages
        // can still be resident. Reclaim once before starting a new search.
        if(firstProbe && bytes>=(limit>headroom?limit-headroom:limit)) {
            malloc_trim(0);
            bytes=current();
        }
#endif
        firstProbe=false;
        return bytes>=limit;
    }
};
}
#endif

int main(int argc,char **argv) {
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
#endif
    if(argc==2 && std::string(argv[1])=="--build-info") {
#if defined(AIP_RELEASE_BUILD) && defined(NDEBUG)
        std::cout << "{\"build_type\":\"Release\"}\n";
#else
        std::cout << "{\"build_type\":\"non-release\"}\n";
#endif
        return 0;
    }
    bool serve=argc==2 && std::string(argv[1])=="--serve";
    bridge::Session::LaneMemoryProbe laneMemoryProbe;
#ifdef __linux__
    LaneMemory laneMemory;
    if(serve)laneMemoryProbe=[&laneMemory](std::uint64_t limit){return laneMemory.reached(limit);};
#endif
    bridge::Session session(std::move(laneMemoryProbe));
    auto process=[&](const bridge::Json &request) {
#ifdef __linux__
        laneMemory.startRequest();
#endif
        bridge::Json response;
        auto *output=std::cout.rdbuf();std::cout.rdbuf(std::cerr.rdbuf());
        try {response=session.search(request);}
        catch(const std::exception &e) {response={{"supported",false},{"reason",e.what()}};}
        std::cout.rdbuf(output);
        if(request.contains("request_id"))response["request_id"]=request["request_id"];
        std::cout << response.dump(-1,' ',true) << '\n' << std::flush;
    };
    if(serve) {
        std::string line;
        while(std::getline(std::cin,line)) {
            try {process(bridge::Json::parse(line));}
            catch(const std::exception &e) {std::cout << bridge::Json({{"supported",false},{"reason",e.what()}}).dump()<<'\n'<<std::flush;}
        }
    } else {
        try {bridge::Json request;std::cin>>request;process(request);}
        catch(const std::exception &e) {std::cout<<bridge::Json({{"supported",false},{"reason",e.what()}}).dump()<<'\n';}
    }
    return 0;
}
