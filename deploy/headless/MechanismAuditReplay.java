import com.google.gson.GsonBuilder;
import com.megacrit.cardcrawl.characters.AbstractPlayer;
import com.megacrit.cardcrawl.dungeons.AbstractDungeon;
import com.megacrit.cardcrawl.helpers.CardLibrary;
import com.megacrit.cardcrawl.relics.EmotionChip;
import com.megacrit.cardcrawl.relics.HoveringKite;
import com.megacrit.cardcrawl.headless.GameKernel;
import com.megacrit.cardcrawl.rooms.MonsterRoom;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Map;

/** Run real, deterministic early combat transitions in a disposable profile. */
public final class MechanismAuditReplay {
    private static void enter(HeadlessFlowKernel kernel, String encounter, AbstractPlayer.PlayerClass role, int ascension) {
        kernel.newRun(20261202L, role, ascension);
        if (kernel.phase() == GameKernel.Phase.NEOW) kernel.chooseDialogOption(0);
        if (kernel.phase() != GameKernel.Phase.MAP) throw new AssertionError(kernel.phase());
        var node = AbstractDungeon.map.get(0).stream().filter(n -> n.hasEdges()).findFirst().orElseThrow();
        node.room = new MonsterRoom();
        AbstractDungeon.monsterList.add(0, encounter);
        // Keep the real starting deck and play only END. Extend HP so the
        // trace reaches the audited rolls and the Heart's second buff.
        AbstractDungeon.player.maxHealth = 1000;
        AbstractDungeon.player.currentHealth = 1000;
        if (kernel.chooseMapNode(node.x, node.y) != GameKernel.Phase.PLAYER_TURN)
            throw new AssertionError(encounter + ": " + kernel.phase());
    }

    public static void main(String[] args) throws Exception {
        Path save = Path.of(args[1]).toRealPath();
        if (!save.getFileName().toString().startsWith("mechanism-replay-"))
            throw new IllegalArgumentException("Expected a disposable mechanism replay profile");
        GameKernel.boot(args[0], save.toString());
        var kernel = new HeadlessFlowKernel();
        String encounter = args[3];
        int ascension = args.length > 5 ? Integer.parseInt(args[5]) : 19;
        boolean kite = encounter.equals("Hovering Kite"), chip = encounter.equals("Emotion Chip");
        enter(kernel, kite || chip ? "Cultist" : encounter, kite ? AbstractPlayer.PlayerClass.THE_SILENT
                : chip ? AbstractPlayer.PlayerClass.DEFECT : AbstractPlayer.PlayerClass.IRONCLAD, ascension);
        if (encounter.equals("Time Eater")) {
            var boss = AbstractDungeon.getMonsters().monsters.get(0);
            boss.currentHealth = boss.maxHealth / 2 - 1;
        }
        var player = AbstractDungeon.player;
        if (kite || chip) {
            player.relics.add(kite ? new HoveringKite() : new EmotionChip());
            player.hand.addToBottom(CardLibrary.getCard(kite ? "Calculated Gamble" : "Bloodletting").makeCopy());
            player.hand.refreshHandLayout();
        }
        var frames = new ArrayList<Map<String, Object>>();
        var commands = new ArrayList<Map<String, Object>>();
        frames.add(HeadlessCombatExport.capture(kernel));
        if (kite || chip) {
            if(kernel.playCard(0, -1) != GameKernel.Phase.PLAYER_TURN)
                throw new AssertionError(encounter + ": " + kernel.phase());
            commands.add(Map.of("type", "CARD", "card_index", 0, "monster_index", -1));
            frames.add(HeadlessCombatExport.capture(kernel));
        }
        for (int i = 0; i < Integer.parseInt(args[4]); ++i) {
            if (kernel.endTurn() != GameKernel.Phase.PLAYER_TURN)
                throw new AssertionError(encounter + ": " + kernel.phase());
            commands.add(Map.of("type", "END"));
            frames.add(HeadlessCombatExport.capture(kernel));
        }
        var json = new GsonBuilder().serializeNulls().create();
        Files.writeString(Path.of(args[2]), json.toJson(Map.of("frames", frames, "commands", commands)));
    }
}
