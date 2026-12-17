/** 官网页面分别读取四种响应。所有业务字段都取自自动生成的公开契约。 */
import type {Home, PersonSummary, PersonDetail, PublicPublication} from './public-api';
export type * from './public-api';

export interface PublicPages {
  home: Home;
  people: PersonSummary[];
  detail: PersonDetail;
  publications: PublicPublication[];
}
