# 剩余数据合成配方验收

逐配方执行记录见[验收矩阵](validation-synthesis-acceptance-20261120.json)。官方任务、数据版本、源回合数和抽样文件见[发布清单](validation-synthesis-official-inventory-20261120.json)。

| 模块 | 登记配方 | 结果 |
|---|---:|---|
| LIBERO | 130 | 通过，逐帧有差异 130 |
| ManiSkill | 92 | 60 个既有资格已复核，31 个新增配方的单环境参考逐帧一致，1 个卡在成功筛选 |
| RoboCasa | 132 | 通过，逐帧有差异 12，既有资格已复核 60，按约定未实跑 60 |
| RoboTwin | 100 | 既有资格已复核 100 |
| RoboDojo | 0 | 35 份训练源逐任务抽样，缺原生训练场景初态映射 |
| SimplerEnv | 0 | 已核对 2 条真实动作诊断路径，缺对应任务成功回合 |

范围为当前登记的 454 个配方。RoboCasa 固定发布表中的 350 份仿真人工演示归档按任务和 split 核对，其中 12 个已有原生源回放配方。其余 338 份列在发布清单，仅完成归档映射。常规 MimicGen 发布清单中的 60 个任务都能匹配模板，工作台为每个任务提供默认和最多 100 条源演示两种模式。按既有约定，可选模式仅核验输入。

RoboTwin 的逐任务 clean/randomized 对照沿用同种子、同双臂路径的报告，另核验现行执行身份及保留数据、导出和读回记录。已有 ManiSkill 完整轨迹与 RoboCasa MG60 配方均按各自的历史任务记录匹配。[RoboTwin 路径对照](validation-robotwin-recipe-matrix-20261119.md) · [ManiSkill 完整轨迹](validation-maniskill-full-trajectories-20261120.md) · [RoboCasa MG60](validation-robocasa-mg60-20261120.md)

## LIBERO 源回放

五套件的 BDDL、评测初态文件和 HDF5 任务逐项对应，共 6,500 条演示、1,007,618 个动作。生成实际使用选中演示的模型 XML 和第一个 MuJoCo 状态。平台在任务首次成功时截断，独立参考继续执行原始动作到源末尾。表中的训练帧数为工作台 LeRobot 读回的动作数。不同帧按零容差统计，官方回放与发布源的差异分列在配套 JSON。双物体入篮任务中，同一源回合的官方首次成功为第 317 步。将逐步采样改为平台使用的 forward、后处理和强制观测后，首次成功与工作台同为第 316 步；所有对照字段逐帧相等。

| 套件 / 任务 | 源数 | 演示 | 平台帧 / 源步 | 官方首次成功步 / 平台截断时成功 / 源末成功 | 结果 |
|---|---:|---|---:|---|---|
| libero_spatial / pick_up_the_black_bowl_on_the_cookie_box_and_place_it_on_the_plate | 50 | demo_42 | 74 / 89 | 75 / 否 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_between_the_plate_and_the_ramekin_and_place_it_on_the_plate | 50 | demo_42 | 76 / 109 | 76 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / turn_on_the_stove | 50 | demo_42 | 76 / 87 | 76 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE5_close_the_top_drawer_of_the_cabinet | 50 | demo_42 | 71 / 82 | 71 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_salad_dressing_and_place_it_in_the_basket | 50 | demo_42 | 113 / 124 | 113 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_back_compartment_of_the_caddy | 50 | demo_42 | 179 / 190 | 179 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / LIVING_ROOM_SCENE2_put_both_the_alphabet_soup_and_the_tomato_sauce_in_the_basket | 50 | demo_42 | 286 / 297 | 286 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / LIVING_ROOM_SCENE2_put_both_the_cream_cheese_box_and_the_butter_in_the_basket | 50 | demo_42 | 244 / 255 | 245 / 否 / 是 | 通过，逐帧有差异 |
| libero_10 / KITCHEN_SCENE3_turn_on_the_stove_and_put_the_moka_pot_on_it | 50 | demo_42 | 218 / 240 | 218 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / KITCHEN_SCENE4_put_the_black_bowl_in_the_bottom_drawer_of_the_cabinet_and_close_it | 50 | demo_42 | 280 / 291 | 280 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / LIVING_ROOM_SCENE5_put_the_white_mug_on_the_left_plate_and_put_the_yellow_and_white_mug_on_the_right_plate | 50 | demo_42 | 204 / 251 | 204 / 是 / 否 | 通过，逐帧有差异 |
| libero_10 / LIVING_ROOM_SCENE6_put_the_white_mug_on_the_plate_and_put_the_chocolate_pudding_to_the_right_of_the_plate | 50 | demo_42 | 231 / 242 | 231 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / LIVING_ROOM_SCENE1_put_both_the_alphabet_soup_and_the_cream_cheese_box_in_the_basket | 50 | demo_42 | 316 / 328 | 317 / 否 / 是 | 通过，逐帧有差异 |
| libero_10 / KITCHEN_SCENE8_put_both_moka_pots_on_the_stove | 50 | demo_42 | 368 / 378 | 368 / 是 / 是 | 通过，逐帧有差异 |
| libero_10 / KITCHEN_SCENE6_put_the_yellow_and_white_mug_in_the_microwave_and_close_it | 50 | demo_42 | 278 / 288 | 278 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_next_to_the_ramekin_and_place_it_on_the_plate | 50 | demo_42 | 107 / 137 | 107 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_from_table_center_and_place_it_on_the_plate | 50 | demo_42 | 106 / 138 | 106 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_in_the_top_drawer_of_the_wooden_cabinet_and_place_it_on_the_plate | 50 | demo_42 | 112 / 127 | 112 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_on_the_ramekin_and_place_it_on_the_plate | 50 | demo_42 | 133 / 144 | 133 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_next_to_the_cookie_box_and_place_it_on_the_plate | 50 | demo_42 | 102 / 114 | 102 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_on_the_stove_and_place_it_on_the_plate | 50 | demo_44 | 114 / 141 | 114 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_next_to_the_plate_and_place_it_on_the_plate | 50 | demo_42 | 86 / 97 | 86 / 是 / 是 | 通过，逐帧有差异 |
| libero_spatial / pick_up_the_black_bowl_on_the_wooden_cabinet_and_place_it_on_the_plate | 50 | demo_43 | 117 / 128 | 117 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_alphabet_soup_and_place_it_in_the_basket | 50 | demo_42 | 149 / 160 | 149 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_cream_cheese_and_place_it_in_the_basket | 50 | demo_42 | 128 / 139 | 128 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_bbq_sauce_and_place_it_in_the_basket | 50 | demo_42 | 163 / 174 | 163 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_ketchup_and_place_it_in_the_basket | 50 | demo_42 | 130 / 141 | 130 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_tomato_sauce_and_place_it_in_the_basket | 50 | demo_43 | 166 / 177 | 166 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_butter_and_place_it_in_the_basket | 50 | demo_42 | 142 / 153 | 142 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_milk_and_place_it_in_the_basket | 50 | demo_42 | 159 / 173 | 159 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_chocolate_pudding_and_place_it_in_the_basket | 50 | demo_42 | 140 / 151 | 140 / 是 / 是 | 通过，逐帧有差异 |
| libero_object / pick_up_the_orange_juice_and_place_it_in_the_basket | 50 | demo_42 | 115 / 126 | 115 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / open_the_middle_drawer_of_the_cabinet | 50 | demo_42 | 120 / 131 | 120 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_bowl_on_the_stove | 50 | demo_42 | 87 / 98 | 87 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_wine_bottle_on_top_of_the_cabinet | 50 | demo_42 | 119 / 137 | 119 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / open_the_top_drawer_and_put_the_bowl_inside | 50 | demo_42 | 193 / 204 | 193 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_bowl_on_top_of_the_cabinet | 50 | demo_42 | 78 / 95 | 78 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / push_the_plate_to_the_front_of_the_stove | 50 | demo_43 | 171 / 182 | 173 / 否 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_cream_cheese_in_the_bowl | 50 | demo_42 | 101 / 112 | 101 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_bowl_on_the_plate | 50 | demo_42 | 76 / 103 | 75 / 是 / 是 | 通过，逐帧有差异 |
| libero_goal / put_the_wine_bottle_on_the_rack | 50 | demo_42 | 129 / 138 | 127 / 是 / 否 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_close_the_top_drawer_of_the_cabinet | 50 | demo_42 | 65 / 76 | 65 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_close_the_top_drawer_of_the_cabinet_and_put_the_black_bowl_on_top_of_it | 50 | demo_42 | 192 / 208 | 192 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_put_the_black_bowl_in_the_top_drawer_of_the_cabinet | 50 | demo_42 | 110 / 123 | 110 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_put_the_butter_at_the_back_in_the_top_drawer_of_the_cabinet_and_close_it | 50 | demo_42 | 185 / 194 | 185 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_put_the_butter_at_the_front_in_the_top_drawer_of_the_cabinet_and_close_it | 50 | demo_42 | 157 / 167 | 157 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE10_put_the_chocolate_pudding_in_the_top_drawer_of_the_cabinet_and_close_it | 50 | demo_42 | 156 / 168 | 156 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE1_open_the_bottom_drawer_of_the_cabinet | 50 | demo_42 | 128 / 138 | 128 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE1_open_the_top_drawer_of_the_cabinet | 50 | demo_42 | 72 / 83 | 72 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE1_open_the_top_drawer_of_the_cabinet_and_put_the_bowl_in_it | 50 | demo_42 | 187 / 197 | 187 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE1_put_the_black_bowl_on_the_plate | 50 | demo_42 | 124 / 136 | 125 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE1_put_the_black_bowl_on_top_of_the_cabinet | 50 | demo_42 | 134 / 144 | 132 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_open_the_top_drawer_of_the_cabinet | 50 | demo_42 | 59 / 70 | 59 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_put_the_black_bowl_at_the_back_on_the_plate | 50 | demo_42 | 91 / 105 | 92 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_put_the_black_bowl_at_the_front_on_the_plate | 50 | demo_42 | 128 / 144 | 128 / 是 / 否 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_put_the_middle_black_bowl_on_the_plate | 50 | demo_42 | 96 / 107 | 96 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_put_the_middle_black_bowl_on_top_of_the_cabinet | 50 | demo_42 | 110 / 125 | 110 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_stack_the_black_bowl_at_the_front_on_the_black_bowl_in_the_middle | 50 | demo_42 | 180 / 191 | 176 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE2_stack_the_middle_black_bowl_on_the_back_black_bowl | 50 | demo_42 | 83 / 98 | 83 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE3_put_the_frying_pan_on_the_stove | 50 | demo_42 | 178 / 195 | 178 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE3_put_the_moka_pot_on_the_stove | 50 | demo_42 | 141 / 152 | 141 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE3_turn_on_the_stove | 50 | demo_42 | 89 / 100 | 89 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE3_turn_on_the_stove_and_put_the_frying_pan_on_it | 50 | demo_42 | 267 / 278 | 267 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_close_the_bottom_drawer_of_the_cabinet | 50 | demo_42 | 87 / 98 | 87 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_close_the_bottom_drawer_of_the_cabinet_and_open_the_top_drawer | 50 | demo_42 | 234 / 245 | 234 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_put_the_black_bowl_in_the_bottom_drawer_of_the_cabinet | 50 | demo_42 | 160 / 167 | 160 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_put_the_black_bowl_on_top_of_the_cabinet | 50 | demo_42 | 150 / 163 | 150 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_put_the_wine_bottle_in_the_bottom_drawer_of_the_cabinet | 50 | demo_42 | 112 / 116 | 112 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE4_put_the_wine_bottle_on_the_wine_rack | 50 | demo_42 | 204 / 240 | 204 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE5_put_the_black_bowl_in_the_top_drawer_of_the_cabinet | 50 | demo_42 | 103 / 114 | 103 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE5_put_the_black_bowl_on_the_plate | 50 | demo_42 | 122 / 142 | 123 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE5_put_the_black_bowl_on_top_of_the_cabinet | 50 | demo_42 | 139 / 152 | 141 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE5_put_the_ketchup_in_the_top_drawer_of_the_cabinet | 50 | demo_42 | 164 / 173 | 164 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE6_close_the_microwave | 50 | demo_42 | 239 / 251 | 239 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE6_put_the_yellow_and_white_mug_to_the_front_of_the_white_mug | 50 | demo_42 | 111 / 121 | 111 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE7_open_the_microwave | 50 | demo_42 | 129 / 141 | 129 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE7_put_the_white_bowl_on_the_plate | 50 | demo_43 | 145 / 158 | 145 / 是 / 否 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE7_put_the_white_bowl_to_the_right_of_the_plate | 50 | demo_42 | 100 / 115 | 100 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE8_put_the_right_moka_pot_on_the_stove | 50 | demo_42 | 225 / 236 | 225 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE8_turn_off_the_stove | 50 | demo_42 | 134 / 142 | 134 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_put_the_frying_pan_on_the_cabinet_shelf | 50 | demo_42 | 161 / 172 | 161 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_put_the_frying_pan_on_top_of_the_cabinet | 50 | demo_42 | 158 / 177 | 158 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_put_the_frying_pan_under_the_cabinet_shelf | 50 | demo_42 | 173 / 184 | 173 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_put_the_white_bowl_on_top_of_the_cabinet | 50 | demo_42 | 166 / 177 | 166 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_turn_on_the_stove | 50 | demo_42 | 117 / 128 | 117 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / KITCHEN_SCENE9_turn_on_the_stove_and_put_the_frying_pan_on_it | 50 | demo_42 | 215 / 227 | 216 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE1_pick_up_the_alphabet_soup_and_put_it_in_the_basket | 50 | demo_44 | 132 / 143 | 132 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE1_pick_up_the_cream_cheese_box_and_put_it_in_the_basket | 50 | demo_42 | 140 / 151 | 140 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE1_pick_up_the_ketchup_and_put_it_in_the_basket | 50 | demo_42 | 134 / 145 | 134 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE1_pick_up_the_tomato_sauce_and_put_it_in_the_basket | 50 | demo_42 | 156 / 168 | 156 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE2_pick_up_the_alphabet_soup_and_put_it_in_the_basket | 50 | demo_42 | 121 / 131 | 121 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE2_pick_up_the_butter_and_put_it_in_the_basket | 50 | demo_42 | 122 / 133 | 122 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE2_pick_up_the_milk_and_put_it_in_the_basket | 50 | demo_42 | 94 / 105 | 94 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE2_pick_up_the_orange_juice_and_put_it_in_the_basket | 50 | demo_42 | 137 / 148 | 137 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE2_pick_up_the_tomato_sauce_and_put_it_in_the_basket | 50 | demo_42 | 89 / 99 | 89 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE3_pick_up_the_alphabet_soup_and_put_it_in_the_tray | 50 | demo_42 | 113 / 124 | 114 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE3_pick_up_the_butter_and_put_it_in_the_tray | 50 | demo_42 | 82 / 93 | 82 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE3_pick_up_the_cream_cheese_and_put_it_in_the_tray | 50 | demo_42 | 121 / 132 | 121 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE3_pick_up_the_ketchup_and_put_it_in_the_tray | 50 | demo_43 | 121 / 132 | 121 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE3_pick_up_the_tomato_sauce_and_put_it_in_the_tray | 50 | demo_42 | 130 / 141 | 130 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE4_pick_up_the_black_bowl_on_the_left_and_put_it_in_the_tray | 50 | demo_42 | 102 / 112 | 102 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE4_pick_up_the_chocolate_pudding_and_put_it_in_the_tray | 50 | demo_42 | 131 / 142 | 131 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE4_pick_up_the_salad_dressing_and_put_it_in_the_tray | 50 | demo_42 | 104 / 115 | 104 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE4_stack_the_left_bowl_on_the_right_bowl_and_place_them_in_the_tray | 50 | demo_42 | 209 / 220 | 209 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE4_stack_the_right_bowl_on_the_left_bowl_and_place_them_in_the_tray | 50 | demo_42 | 219 / 231 | 220 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE5_put_the_red_mug_on_the_left_plate | 50 | demo_43 | 126 / 137 | 126 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE5_put_the_red_mug_on_the_right_plate | 50 | demo_42 | 113 / 124 | 113 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE5_put_the_white_mug_on_the_left_plate | 50 | demo_42 | 76 / 103 | 76 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE5_put_the_yellow_and_white_mug_on_the_right_plate | 50 | demo_42 | 101 / 112 | 101 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE6_put_the_chocolate_pudding_to_the_left_of_the_plate | 50 | demo_42 | 106 / 117 | 106 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE6_put_the_chocolate_pudding_to_the_right_of_the_plate | 50 | demo_42 | 69 / 80 | 69 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE6_put_the_red_mug_on_the_plate | 50 | demo_42 | 102 / 113 | 102 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / LIVING_ROOM_SCENE6_put_the_white_mug_on_the_plate | 50 | demo_42 | 139 / 149 | 139 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_front_compartment_of_the_caddy | 50 | demo_42 | 178 / 186 | 178 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_left_compartment_of_the_caddy | 50 | demo_42 | 125 / 136 | 125 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE1_pick_up_the_book_and_place_it_in_the_right_compartment_of_the_caddy | 50 | demo_42 | 141 / 152 | 141 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE1_pick_up_the_yellow_and_white_mug_and_place_it_to_the_right_of_the_caddy | 50 | demo_42 | 115 / 126 | 115 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE2_pick_up_the_book_and_place_it_in_the_back_compartment_of_the_caddy | 50 | demo_42 | 119 / 131 | 119 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE2_pick_up_the_book_and_place_it_in_the_front_compartment_of_the_caddy | 50 | demo_42 | 100 / 112 | 100 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE2_pick_up_the_book_and_place_it_in_the_left_compartment_of_the_caddy | 50 | demo_42 | 94 / 105 | 94 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE2_pick_up_the_book_and_place_it_in_the_right_compartment_of_the_caddy | 50 | demo_42 | 118 / 129 | 118 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE3_pick_up_the_book_and_place_it_in_the_front_compartment_of_the_caddy | 50 | demo_43 | 172 / 182 | 171 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE3_pick_up_the_book_and_place_it_in_the_left_compartment_of_the_caddy | 50 | demo_42 | 94 / 105 | 94 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE3_pick_up_the_book_and_place_it_in_the_right_compartment_of_the_caddy | 50 | demo_42 | 106 / 117 | 106 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE3_pick_up_the_red_mug_and_place_it_to_the_right_of_the_caddy | 50 | demo_42 | 111 / 121 | 111 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE3_pick_up_the_white_mug_and_place_it_to_the_right_of_the_caddy | 50 | demo_42 | 90 / 100 | 90 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE4_pick_up_the_book_in_the_middle_and_place_it_on_the_cabinet_shelf | 50 | demo_42 | 145 / 156 | 145 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE4_pick_up_the_book_on_the_left_and_place_it_on_top_of_the_shelf | 50 | demo_42 | 124 / 144 | 125 / 否 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE4_pick_up_the_book_on_the_right_and_place_it_on_the_cabinet_shelf | 50 | demo_42 | 81 / 93 | 81 / 是 / 是 | 通过，逐帧有差异 |
| libero_90 / STUDY_SCENE4_pick_up_the_book_on_the_right_and_place_it_under_the_cabinet_shelf | 50 | demo_42 | 113 / 124 | 113 / 是 / 是 | 通过，逐帧有差异 |

## RoboCasa 源回放

这 12 个配方从绑定的人类演示还原初态并执行原始 12 维动作。用同一成功候选的种子独立调用官方 playback，检查返回的观察、奖励和成功标记。工作台导出按 LeRobot 0.4.4 读回。RoboCasa v2.1 独立导出使用工作台保存的动作及动作前物理状态，在官方转换器中重新渲染腕、左、右三路 256×256 图像。其视频读回比对的是已编码的发布帧。CloseDrawer 的控制实验逐次改变了两个环节。采用平台的采样顺序后，重置帧恢复一致，后续状态和图像仍有不同。再加入初态恢复后的控制器原点刷新，160 步的所有对照字段完全相等。原始 HDF5 demo 顺序和 100_demos 掩码仍未确认。

| 任务 | 源数 | 源回合 | 工作台帧 | 官方 v2.1 已解码相机帧 | 结果 |
|---|---:|---|---:|---:|---|
| PickPlaceCounterToSink | 108 | episode_000042 | 155 | 465 | 通过，逐帧有差异 |
| PickPlaceCabinetToCounter | 106 | episode_000042 | 158 | 474 | 通过，逐帧有差异 |
| PickPlaceStoveToCounter | 109 | episode_000042 | 221 | 663 | 通过，逐帧有差异 |
| PickPlaceCounterToStove | 108 | episode_000042 | 245 | 735 | 通过，逐帧有差异 |
| PickPlaceCounterToCabinet | 108 | episode_000042 | 207 | 621 | 通过，逐帧有差异 |
| PickPlaceCounterToDrawer | 107 | episode_000042 | 219 | 657 | 通过，逐帧有差异 |
| PickPlaceDrawerToCounter | 103 | episode_000042 | 357 | 1071 | 通过，逐帧有差异 |
| PickPlaceCounterToMicrowave | 110 | episode_000042 | 446 | 1338 | 通过，逐帧有差异 |
| PickPlaceMicrowaveToCounter | 112 | episode_000042 | 355 | 1065 | 通过，逐帧有差异 |
| PickPlaceSinkToCounter | 108 | episode_000042 | 303 | 909 | 通过，逐帧有差异 |
| OpenDrawer | 102 | episode_000042 | 168 | 504 | 通过，逐帧有差异 |
| CloseDrawer | 110 | episode_000042 | 160 | 480 | 通过，逐帧有差异 |

## ManiSkill 新增公开源与模仿学习预设

新增 18 个公开原动作回放和 13 个官方 IL 转换预设。20 份输入的 HDF5 与 JSON 按官方版本核对，共 18,181 个回合、1,811,144 个动作。PegInsertionSide 的 RL 输入采用经逐帧验证的两个单环境物体名映射。工作台按单环境生成，另按 IL 脚本运行相应 CPU/GPU 批宽。两种比较分别列出。

| 配方 | 源数 | 源回合 | 工作台帧 | 单环境参考 | 官方批宽参考 |
|---|---:|---|---:|---|---|
| PushT-v1.panda_stick.source_replay.pd_ee_delta_pose.v1 | 719 | — | — | 既有资格已复核 | 单环境 |
| PushT-v1.panda_stick.source_replay.pd_ee_delta_pos.v1 | 888 | — | — | 既有卡点 | 单环境 |
| DrawTriangle-v1.panda_stick.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 215 | 通过，逐帧完全一致 | 单环境 |
| DrawTriangle-v1.panda_stick.source_replay.motionplanning.pd_ee_delta_pos.il_rgb.v1 | 1000 | traj_42 | 215 | 通过，逐帧完全一致 | 10，完全一致 |
| LiftPegUpright-v1.panda.source_replay.rl.pd_ee_delta_pose.v1 | 1015 | traj_42 | 20 | 通过，逐帧完全一致 | 单环境 |
| PegInsertionSide-v1.panda_wristcam.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 141 | 通过，逐帧完全一致 | 单环境 |
| PegInsertionSide-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pose.il_state.v1 | 1000 | traj_42 | 141 | 通过，逐帧完全一致 | 10，完全一致 |
| PegInsertionSide-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pose.il_rgb.v1 | 1000 | traj_42 | 141 | 通过，逐帧完全一致 | 10，完全一致 |
| PegInsertionSide-v1.panda_wristcam.source_replay.rl.pd_joint_delta_pos.v1 | 1000 | traj_43 | 50 | 通过，逐帧完全一致 | 单环境 |
| PickCube-v1.panda.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 89 | 通过，逐帧完全一致 | 单环境 |
| PickCube-v1.panda.source_replay.motionplanning.pd_ee_delta_pos.il_state.v1 | 1000 | traj_42 | 89 | 通过，逐帧完全一致 | 10，完全一致 |
| PickCube-v1.panda.source_replay.motionplanning.pd_ee_delta_pos.il_rgb.v1 | 1000 | traj_42 | 89 | 通过，逐帧完全一致 | 10，完全一致 |
| PickCube-v1.panda.source_replay.rl.pd_ee_delta_pos.v1 | 1022 | traj_42 | 50 | 通过，逐帧完全一致 | 单环境 |
| PickCube-v1.panda.source_replay.rl.pd_ee_delta_pose.v1 | 1013 | traj_42 | 50 | 通过，逐帧完全一致 | 单环境 |
| PickCube-v1.panda.source_replay.rl.pd_joint_delta_pos.v1 | 997 | traj_44 | 50 | 通过，逐帧完全一致 | 单环境 |
| PickCube-v1.panda.source_replay.teleop.pd_joint_pos.v1 | 10 | traj_2 | 82 | 通过，逐帧完全一致 | 单环境 |
| PlugCharger-v1.panda_wristcam.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 195 | 通过，逐帧完全一致 | 单环境 |
| PullCubeTool-v1.panda.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 244 | 通过，逐帧完全一致 | 单环境 |
| PushCube-v1.panda.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 69 | 通过，逐帧完全一致 | 单环境 |
| PushCube-v1.panda.source_replay.motionplanning.pd_ee_delta_pos.il_state.v1 | 1000 | traj_42 | 69 | 通过，逐帧完全一致 | 10，完全一致 |
| PushCube-v1.panda.source_replay.motionplanning.pd_ee_delta_pos.il_rgb.v1 | 1000 | traj_42 | 69 | 通过，逐帧完全一致 | 10，完全一致 |
| RollBall-v1.panda.source_replay.rl.pd_ee_delta_pos.v1 | 688 | traj_61 | 37 | 通过，逐帧完全一致 | 单环境 |
| StackCube-v1.panda_wristcam.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 109 | 通过，逐帧完全一致 | 单环境 |
| StackCube-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pos.il_state.v1 | 1000 | traj_42 | 109 | 通过，逐帧完全一致 | 10，完全一致 |
| StackCube-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pos.il_rgb.v1 | 1000 | traj_42 | 109 | 通过，逐帧完全一致 | 10，完全一致 |
| StackCube-v1.panda_wristcam.source_replay.rl.pd_ee_delta_pos.v1 | 902 | traj_46 | 50 | 通过，逐帧完全一致 | 单环境 |
| StackCube-v1.panda_wristcam.source_replay.rl.pd_ee_delta_pose.v1 | 995 | traj_44 | 31 | 通过，逐帧完全一致 | 单环境 |
| StackCube-v1.panda_wristcam.source_replay.rl.pd_joint_delta_pos.v1 | 932 | traj_52 | 49 | 通过，逐帧完全一致 | 单环境 |
| StackPyramid-v1.panda_wristcam.source_replay.motionplanning.pd_joint_pos.v1 | 1000 | traj_42 | 179 | 通过，逐帧完全一致 | 单环境 |
| StackPyramid-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pose.il_state.v1 | 1000 | traj_42 | 179 | 通过，逐帧完全一致 | 10，完全一致 |
| StackPyramid-v1.panda_wristcam.source_replay.motionplanning.pd_ee_delta_pose.il_rgb.v1 | 1000 | traj_42 | 179 | 通过，逐帧完全一致 | 10，完全一致 |
| PushT-v1.panda_stick.source_replay.rl.pd_ee_delta_pos.il_rgb.v1 | 888 | traj_49 | 100 | 通过，逐帧完全一致 | 256，有差异 |
| PushT-v1.panda_stick.source_replay.rl.pd_ee_delta_pose.il_state.v1 | 719 | traj_67 | 100 | 通过，逐帧完全一致 | 1024，有差异 |

## 验收结果的适用范围

LIBERO 已获得独立参考的 130 个配方共 18,052 个工作台动作步。独立官方回放在平台截断帧未达到成功的有 13 个，完整源动作执行到末步未达到成功的有 4 个，完整回放从未达到成功的有 0 个。每个回合都分别记录首次成功步、平台截断时的状态和完整源末状态。[LIBERO 逐字段对照](validation-synthesis-libero-comparisons-20261120.json)

ManiSkill 原始位置控制 PushT v1 在固定官方回放中单环境 0/888 个源回合成功。32 环境诊断接受 5/888 个，历史 IK 的单环境诊断复现其中 2/5 个。这一配方保留成功筛选卡点。新增的两个 PushT IL 配方均独立取得原生成功；GPU 批宽下的逐帧差异已单列。[ManiSkill 单环境与官方批宽](validation-synthesis-maniskill-comparisons-20261120.json)

RoboCasa 工作台 v3 和官方 v2.1 分别核对。v2.1 的腕、左、右三路视频共解码 8,982 帧，导出输入及 Parquet 摘要按配方保存。[RoboCasa 逐字段与导出对照](validation-synthesis-robocasa-comparisons-20261120.json)

## 回归与本地证据

主工作台复核本轮 173 份原生验收记录、普通生成计划和已关联的数据资产，另核对 220 份既有资格。后端完整回归 9,233 项通过、1 项跳过，前端构建完成，29 项测试全部通过。本机逐帧差异、回合数据、读回记录和作业关联保存在 `.local-data/validation/remaining-synthesis-20261120/`。

## 发布数据和原生生成卡点

RoboDojo 的公开训练包、逐任务 HDF5 抽样和 LeRobot 回合索引，以及 SimplerEnv 的两条真实动作诊断路径均列入发布清单。RoboDojo 缺训练回合到物理场景初态的映射；固定 SimplerEnv 的动作诊断使用与桌面隔离的机械臂场景，不能验证原任务成功。[RoboDojo](../benchmarks/robodojo.md) · [SimplerEnv](../benchmarks/simpler.md)
