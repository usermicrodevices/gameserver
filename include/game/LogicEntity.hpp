#pragma once

#include <memory>
#include <mutex>
#include <unordered_map>

#include <glm/glm.hpp>

#include "config/ConfigManager.hpp"
#include "logging/Logger.hpp"
#include "network/BinaryProtocol.hpp"
#include "network/ConnectionManager.hpp"

#include "game/NPCSystem.hpp"
#include "game/MobSystem.hpp"
#include "game/EntityManager.hpp"
#include "game/CollisionSystem.hpp"
#include "game/LootTableManager.hpp"

class LogicEntity {
public:
    static LogicEntity& GetInstance();

    void Initialize();
    void Shutdown();

    uint64_t SpawnNPC(NPCType type, const glm::vec3& position, uint64_t ownerId = 0);
    void DespawnNPC(uint64_t npcId);
    void UpdateNPCs(float deltaTime);
    NPCEntity* GetNPCEntity(uint64_t npcId);

    GameEntity* GetEntity(uint64_t entityId);

    CollisionResult CheckCollision(const glm::vec3& position, float radius, uint64_t excludeEntityId = 0, std::chrono::milliseconds timeout = std::chrono::milliseconds::max());
    bool Raycast(const glm::vec3& origin, const glm::vec3& direction, float maxDistance, RaycastHit& hit);
    void UpdateCollisions(float deltaTime);

    void CreateLootEntity(const glm::vec3& position, std::shared_ptr<LootItem> item, int quantity);

    int GetActiveNPCCount() const;

private:
    LogicEntity();
    ~LogicEntity();

    std::atomic<bool> running_;
    static std::mutex instanceMutex_;
    static LogicEntity* instance_;

    std::unique_ptr<NPCManager> npcManager_;
    std::mutex npcMutex_;

    MobSystem& mobSystem_;
    EntityManager& entityManager_;
    std::unique_ptr<CollisionSystem> collisionSystem_;

    std::unique_ptr<LootTableManager> lootTableManager_;
    //std::unique_ptr<InventorySystem> inventorySystem_;

    void InitializeNPCSystem();
    void InitializeMobSystem();
    void InitializeCollisionSystem();
};
